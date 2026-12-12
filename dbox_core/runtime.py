from __future__ import annotations

import asyncio
import os
import platform
import shutil
import signal
import subprocess
import sys
import time
from abc import ABC, abstractmethod
from pathlib import Path

from .components import ComponentRegistry
from .models import Console, DboxError, EnvConfig, ProxyConfig
from .store import DboxPaths, EnvStore
from .presets import PresetRegistry


class ContainerEngine:
    def __init__(self, binary: str | None = None) -> None:
        self.binary = binary or self._detect_binary()

    @staticmethod
    def _detect_binary() -> str:
        if override := os.environ.get("DBOX_RUNTIME"):
            return override
        order = ("podman", "docker") if platform.system() == "Darwin" else ("docker", "podman")
        return next((c for c in order if shutil.which(c)), "docker")

    @property
    def host_gateway_name(self) -> str:
        return "host.containers.internal" if self.binary == "podman" else "host.docker.internal"

    def _run(self, *args: str, capture: bool = False) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [self.binary, *args],
            stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
            stderr=subprocess.PIPE if capture else subprocess.DEVNULL,
            text=True,
        )

    def is_running(self, container: str) -> bool:
        res = self._run("inspect", "-f", "{{.State.Running}}", container, capture=True)
        return res.returncode == 0 and res.stdout.strip() == "true"

    def image_exists(self, image: str) -> bool:
        return self._run("image", "inspect", image).returncode == 0

    def rm_force(self, container: str) -> None:
        self._run("rm", "-f", container)

    def rmi_force(self, image: str) -> None:
        self._run("rmi", "-f", image)

    def logs(self, container: str) -> str:
        res = subprocess.run([self.binary, "logs", container], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        return res.stdout

    def commit(self, container: str, target_image: str) -> None:
        res = self._run("commit", container, target_image, capture=True)
        if res.returncode != 0:
            raise DboxError(f"Failed to commit image '{target_image}': {res.stderr.strip()}")

    def build(
        self,
        context_dir: Path,
        tag: str,
        no_cache: bool = False,
        build_args: list[str] | None = None,
    ) -> None:
        cmd = [self.binary, "build", "-t", tag]
        if no_cache:
            cmd.append("--no-cache")
        for arg in build_args or []:
            cmd += ["--build-arg", arg]
        for var in ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy"):
            if os.environ.get(var):
                cmd += ["--build-arg", f"{var}={os.environ[var]}"]
        cmd.append(str(context_dir))
        if (rc := subprocess.run(cmd).returncode) != 0:
            raise DboxError("Container image build failed.", rc)


class BaseProxyTransport(ABC):
    def __init__(self, run_dir: Path) -> None:
        self.run_dir = run_dir
        self.ready_file = run_dir / "net.ready"

    @abstractmethod
    def prepare(self, proxy: ProxyConfig) -> None: ...

    @abstractmethod
    def is_healthy(self, proxy: ProxyConfig) -> bool: ...

    @abstractmethod
    def flags(self, proxy: ProxyConfig) -> list[str]: ...

    @abstractmethod
    def cleanup(self) -> None: ...

    @classmethod
    def for_current_platform(cls, run_dir: Path, gateway_host: str) -> BaseProxyTransport:
        # macOS runs containers in a Linux VM where host Unix sockets cannot cross VirtioFS
        if platform.system() == "Linux":
            return UnixSocketProxyTransport(run_dir)
        return HostGatewayProxyTransport(run_dir, gateway_host)


class UnixSocketProxyTransport(BaseProxyTransport):
    def __init__(self, run_dir: Path) -> None:
        super().__init__(run_dir)
        self.sock_file = run_dir / "proxy.sock"
        self.pid_file = run_dir / "bridge.pid"

    def _is_pid_alive(self) -> bool:
        if not self.pid_file.exists():
            return False
        try:
            os.kill(int(self.pid_file.read_text().strip()), 0)
            return True
        except (ValueError, ProcessLookupError, PermissionError):
            return False

    def is_healthy(self, proxy: ProxyConfig) -> bool:
        return not proxy.is_enabled or (self.sock_file.exists() and self._is_pid_alive())

    def cleanup(self) -> None:
        for pf in (self.pid_file, self.run_dir / "socat.pid"):
            if pf.exists():
                try:
                    os.kill(int(pf.read_text().strip()), signal.SIGTERM)
                except (ValueError, ProcessLookupError, PermissionError):
                    pass
                pf.unlink(missing_ok=True)
        self.sock_file.unlink(missing_ok=True)
        self.ready_file.unlink(missing_ok=True)

    def prepare(self, proxy: ProxyConfig) -> None:
        self.cleanup()
        if not proxy.is_enabled:
            return
        self.run_dir.mkdir(parents=True, exist_ok=True)
        proc = subprocess.Popen(
            [sys.executable, "-m", "dbox_core", "_bridge", str(self.sock_file), proxy.host, str(proxy.port)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.pid_file.write_text(str(proc.pid), encoding="utf-8")
        for _ in range(60):
            if self.sock_file.exists():
                return
            if proc.poll() is not None:
                raise DboxError(f"Failed to start proxy bridge to {proxy.host}:{proxy.port}.")
            time.sleep(0.05)
        raise DboxError(f"Timed out waiting for proxy socket {self.sock_file}.")

    def flags(self, proxy: ProxyConfig) -> list[str]:
        return ["--network", "none", "-e", "DBOX_PROXY_TRANSPORT=unix"]

    @staticmethod
    def serve_bridge(sock_path: str, host: str, port: int) -> None:
        sock = Path(sock_path)
        sock.unlink(missing_ok=True)

        async def pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                while data := await reader.read(65536):
                    writer.write(data)
                    await writer.drain()
            except OSError:
                pass
            finally:
                try:
                    writer.close()
                except OSError:
                    pass

        async def handle(u_reader: asyncio.StreamReader, u_writer: asyncio.StreamWriter) -> None:
            try:
                t_reader, t_writer = await asyncio.open_connection(host, port)
            except OSError:
                u_writer.close()
                return
            await asyncio.gather(pipe(u_reader, t_writer), pipe(t_reader, u_writer), return_exceptions=True)

        async def main() -> None:
            server = await asyncio.start_unix_server(handle, path=str(sock))
            sock.chmod(0o660)
            stop = asyncio.Event()
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGTERM, signal.SIGINT):
                loop.add_signal_handler(sig, stop.set)
            try:
                await stop.wait()
            finally:
                server.close()
                await server.wait_closed()
                sock.unlink(missing_ok=True)

        asyncio.run(main())


class HostGatewayProxyTransport(BaseProxyTransport):
    def __init__(self, run_dir: Path, gateway_host: str) -> None:
        super().__init__(run_dir)
        self.gateway_host = gateway_host

    def prepare(self, proxy: ProxyConfig) -> None:
        self.ready_file.unlink(missing_ok=True)

    def is_healthy(self, proxy: ProxyConfig) -> bool:
        return True

    def cleanup(self) -> None:
        self.ready_file.unlink(missing_ok=True)

    def flags(self, proxy: ProxyConfig) -> list[str]:
        if not proxy.is_enabled:
            return ["--network", "none"]
        target = self.gateway_host if proxy.host in ("127.0.0.1", "localhost", "::1") else proxy.host
        return [
            "--add-host", f"{self.gateway_host}:host-gateway",
            "-e", "DBOX_PROXY_TRANSPORT=gateway",
            "-e", f"DBOX_PROXY_HOST={target}",
            "-e", f"DBOX_PROXY_PORT={proxy.port}",
        ]


class BaseContainerRunner(ABC):
    def __init__(self, paths: DboxPaths, engine: ContainerEngine, env_store: EnvStore) -> None:
        self.paths = paths
        self.engine = engine
        self.env_store = env_store

    @staticmethod
    def net_container_name(env_name: str) -> str:
        return f"dbox-net-{env_name}"

    def _require_image(self, image: str) -> None:
        if not self.engine.image_exists(image):
            hint = " Run `dbox init` first." if image == self.paths.base_image else ""
            raise DboxError(f"Image '{image}' not found.{hint}")


class NetworkAnchorRunner(BaseContainerRunner):
    def is_running(self, env_name: str) -> bool:
        return self.engine.is_running(self.net_container_name(env_name))

    def ensure_started(self, cfg: EnvConfig) -> None:
        cname = self.net_container_name(cfg.name)
        run_dir = self.env_store.run_dir(cfg.name)
        transport = BaseProxyTransport.for_current_platform(run_dir, self.engine.host_gateway_name)

        if self.engine.is_running(cname):
            if transport.is_healthy(cfg.proxy):
                return
            self.stop(cfg.name)

        self._require_image(cfg.image)
        self.engine.rm_force(cname)
        run_dir.mkdir(parents=True, exist_ok=True)
        transport.prepare(cfg.proxy)

        cmd = [
            self.engine.binary, "run", "-d", "--rm", "--name", cname,
            *transport.flags(cfg.proxy),
            "--hostname", cfg.fingerprint.hostname,
            "--cap-add", "NET_ADMIN",
            "--device", "/dev/net/tun:/dev/net/tun",
            "--entrypoint", "/usr/local/bin/dbox-entrypoint-net",
            "-v", f"{run_dir}:/run/dbox",
            "-e", f"DBOX_MAC={cfg.fingerprint.mac}",
            "-e", f"DBOX_PROXY_MODE={cfg.proxy.mode}",
            "-e", f"DBOX_SOCKS_UDP={cfg.proxy.socks_udp}",
        ]
        if cfg.proxy.is_enabled and cfg.proxy.user:
            cmd += ["-e", f"DBOX_PROXY_USER={cfg.proxy.user}", "-e", f"DBOX_PROXY_PASS={cfg.proxy.password}"]
        cmd.append(cfg.image)

        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode != 0:
            transport.cleanup()
            raise DboxError(f"Failed to start network anchor '{cname}': {res.stderr.strip()}")

        if cfg.proxy.is_enabled:
            for _ in range(60):
                if transport.ready_file.exists():
                    return
                if not self.engine.is_running(cname):
                    logs = self.engine.logs(cname)
                    transport.cleanup()
                    raise DboxError(f"Network anchor '{cname}' exited unexpectedly:\n{logs}")
                time.sleep(0.1)
            raise DboxError(f"Timed out waiting for proxy tunnel in '{cfg.name}' to become ready.")

    def stop(self, env_name: str) -> None:
        self.engine.rm_force(self.net_container_name(env_name))
        run_dir = self.env_store.run_dir(env_name)
        BaseProxyTransport.for_current_platform(run_dir, self.engine.host_gateway_name).cleanup()
        shutil.rmtree(run_dir / "tmp", ignore_errors=True)

    def restart(self, cfg: EnvConfig) -> None:
        self.stop(cfg.name)
        self.ensure_started(cfg)


class AppContainerRunner(BaseContainerRunner):
    def __init__(
        self,
        paths: DboxPaths,
        engine: ContainerEngine,
        env_store: EnvStore,
        anchor: NetworkAnchorRunner,
        presets: PresetRegistry,
        components: ComponentRegistry | None = None,
    ) -> None:
        super().__init__(paths, engine, env_store)
        self.anchor = anchor
        self.presets = presets
        self.components = components or ComponentRegistry(paths)

    def build_command(
        self,
        cfg: EnvConfig,
        command: list[str],
        workdir: str | None = None,
        no_cwd: bool = False,
        as_root: bool = False,
        container_name: str | None = None,
        keep_container: bool = False,
    ) -> list[str]:
        chome = f"/home/{cfg.fingerprint.user}"
        home_dir = self.env_store.home_dir(cfg.name)
        mid_file = self.env_store.machine_id_path(cfg.name)

        cmd = [self.engine.binary, "run"]
        if not keep_container:
            cmd.append("--rm")
        if container_name:
            cmd += ["--name", container_name]
        # Map host UID:GID 1:1 in rootless Podman so bind mounts stay writable
        if self.engine.binary == "podman" and not as_root:
            cmd.append("--userns=keep-id")
        tmp_dir = self.env_store.run_dir(cfg.name) / "tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)

        # Only allocate PTY when both stdin and stdout are terminals (avoids \r in command substitution)
        cmd += ["-i", "-t"] if (sys.stdin.isatty() and sys.stdout.isatty()) else ["-i"]
        anchor = self.net_container_name(cfg.name)
        cmd += [
            "--network", f"container:{anchor}",
            "--pid", f"container:{anchor}",
            "-v", f"{tmp_dir}:/tmp",
            "-v", f"{home_dir}:{chome}",
            "-v", f"{mid_file}:/etc/machine-id:ro",
            "-v", f"{mid_file}:/var/lib/dbus/machine-id:ro",
        ]

        for flag, val in (("--cpus", cfg.fingerprint.cpus), ("--memory", cfg.fingerprint.memory), ("--shm-size", cfg.fingerprint.shm_size)):
            if val:
                cmd += [flag, str(val)]

        # Mirror $PWD inside container (rewriting host $HOME -> /home/<user> to hide host username)
        target_cwd = chome
        if not no_cwd and cfg.mount_cwd:
            host_wd = Path(workdir).resolve() if workdir else Path.cwd().resolve()
            mount_spec, target_cwd = self._resolve_cwd_mount(host_wd, chome, home_dir, explicit=bool(workdir))
            if mount_spec:
                cmd += ["-v", mount_spec]
        cmd += ["-w", target_cwd]

        preset_result = self.presets.resolve_for_env(cfg)
        comp = self.components.resolve_for_env(cfg, self.engine.image_exists)
        all_mounts = [*(os.path.expanduser(x) for x in cfg.mounts), *preset_result.mounts, *comp.mounts]
        self._prepare_home_mount_parents(all_mounts, chome, home_dir)
        for m in all_mounts:
            cmd += ["-v", m]

        if cfg.gui or comp.enable_gui:
            self._append_gui_flags(cmd, self.env_store.run_dir(cfg.name))
        if cfg.gpu:
            self._append_gpu_flags(cmd, cfg.gpu)

        env_vars = {
            "TZ": cfg.locale.tz,
            "LANG": cfg.locale.lang,
            "LC_ALL": cfg.locale.lang,
            "LANGUAGE": cfg.locale.language,
            "TERM": os.environ.get("TERM", "xterm-256color"),
            "DBOX_ENV": cfg.name,
            "DBOX_USER": cfg.fingerprint.user,
            "DBOX_UID": str(0 if as_root else os.getuid()),
            "DBOX_GID": str(0 if as_root else os.getgid()),
            "DBOX_PROXY_MODE": cfg.proxy.mode,
            "DBOX_DNS": cfg.proxy.dns,
            **preset_result.env,
            **comp.env,
            **cfg.env,
        }
        for k, v in env_vars.items():
            cmd += ["-e", f"{k}={v}"]

        return [*cmd, comp.image_override or cfg.image, *command]

    @staticmethod
    def _prepare_home_mount_parents(mounts: list[str], chome: str, home_dir: Path) -> None:
        # Pre-create parent dirs inside $HOME as host user so Docker doesn't create root-owned stubs
        prefix = chome.rstrip("/") + "/"
        for spec in mounts:
            parts = spec.split(":")
            if len(parts) < 2 or not parts[1].startswith(prefix):
                continue
            rel = Path(parts[1][len(prefix):])
            parent = home_dir / rel.parent
            if parent != home_dir and not parent.exists():
                parent.mkdir(parents=True, exist_ok=True)
                if rel.parts[0] == ".ssh":
                    (home_dir / ".ssh").chmod(0o700)

    @staticmethod
    def _resolve_cwd_mount(host_wd: Path, chome: str, home_dir: Path, explicit: bool) -> tuple[str | None, str]:
        host_home = Path.home().resolve()
        if host_wd == Path("/"):
            return None, chome
        if host_wd == host_home:
            return (f"{host_wd}:/workspace", "/workspace") if explicit else (None, chome)
        try:
            rel = host_wd.relative_to(host_home)
            # Pre-create mount point as host user so Docker daemon doesn't create it as root:root
            (home_dir / rel).mkdir(parents=True, exist_ok=True)
            target = f"{chome}/{rel.as_posix()}"
        except ValueError:
            target = host_wd.as_posix()
        return f"{host_wd}:{target}", target

    def _append_gpu_flags(self, cmd: list[str], gpu_spec: str) -> None:
        if self.engine.binary == "podman":
            cmd += ["--device", f"nvidia.com/gpu={gpu_spec}"]
        else:
            cmd += ["--gpus", gpu_spec]
        cmd += ["-e", "NVIDIA_DRIVER_CAPABILITIES=all"]
        for icd in (
            "/usr/share/glvnd/egl_vendor.d/10_nvidia.json",
            "/usr/share/vulkan/icd.d/nvidia_icd.json",
        ):
            if Path(icd).is_file():
                cmd += ["-v", f"{icd}:{icd}:ro"]

    @staticmethod
    def _append_gui_flags(cmd: list[str], run_dir: Path) -> None:
        if display := os.environ.get("DISPLAY"):
            if shutil.which("xhost"):
                subprocess.run(["xhost", "+local:"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            cmd += ["-e", f"DISPLAY={display}", "-v", "/tmp/.X11-unix:/tmp/.X11-unix:rw"]
        xdg_rt, wayland = os.environ.get("XDG_RUNTIME_DIR"), os.environ.get("WAYLAND_DISPLAY")
        if xdg_rt and wayland and (Path(xdg_rt) / wayland).exists():
            # Pre-create user-owned XDG_RUNTIME_DIR (0700) so Wayland/GTK clients accept it
            container_xdg = run_dir / "xdg-runtime"
            container_xdg.mkdir(parents=True, exist_ok=True)
            container_xdg.chmod(0o700)
            cmd += [
                "-e", "XDG_SESSION_TYPE=wayland",
                "-e", f"WAYLAND_DISPLAY={wayland}",
                "-e", "XDG_RUNTIME_DIR=/run/dbox-xdg",
                "-v", f"{container_xdg}:/run/dbox-xdg",
                "-v", f"{xdg_rt}/{wayland}:/run/dbox-xdg/{wayland}",
            ]

    def run(
        self,
        env_name: str,
        command: list[str],
        workdir: str | None = None,
        no_cwd: bool = False,
        as_root: bool = False,
    ) -> int:
        cfg = self.env_store.load(env_name)
        self.anchor.ensure_started(cfg)
        docker_cmd = self.build_command(cfg, command, workdir=workdir, no_cwd=no_cwd, as_root=as_root)
        # Replace dbox process directly with container runtime so TTY & signals (Ctrl-C/SIGWINCH) pass through cleanly
        os.execvp(docker_cmd[0], docker_cmd)

    def customize(self, env_name: str) -> str:
        cfg = self.env_store.load(env_name)
        self.anchor.ensure_started(cfg)
        tmp_cname = f"dbox-customize-{env_name}-{os.getpid()}"
        target_image = f"dbox-env-{env_name}:latest"
        Console.info(f"Entering root shell for '{env_name}'. Install packages, then `exit` to save '{target_image}'.")
        try:
            subprocess.run(
                self.build_command(cfg, ["/bin/bash"], no_cwd=True, as_root=True, container_name=tmp_cname, keep_container=True)
            )
            self.engine.commit(tmp_cname, target_image)
            cfg.image = target_image
            self.env_store.save(cfg)
            return target_image
        finally:
            self.engine.rm_force(tmp_cname)
