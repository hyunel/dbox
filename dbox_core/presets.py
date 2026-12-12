from __future__ import annotations

import glob
import json
import os
import platform
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .models import Console, EnvConfig
from .store import DboxPaths


class HostLocator:
    @staticmethod
    def find_command(name: str, exclude_dir: Path | None = None) -> Path | None:
        # Exclude ~/.dbox/bin so bound command shims never resolve to themselves
        excluded = (exclude_dir or DboxPaths.default().bin_dir).resolve()
        path_entries = [
            p for p in os.environ.get("PATH", "").split(os.pathsep)
            if p and Path(os.path.expanduser(p)).resolve() != excluded
        ]
        found = shutil.which(name, path=os.pathsep.join(path_entries))
        if found:
            return Path(found).resolve()
        local_candidate = Path.home() / ".local" / "bin" / name
        if local_candidate.exists():
            return local_candidate.resolve()
        return None

    @staticmethod
    def resolve_path(spec: str) -> Path | None:
        expanded = os.path.expanduser(spec)
        if glob.has_magic(expanded):
            matches = sorted(glob.glob(expanded), reverse=True)
            return Path(matches[0]).resolve() if matches else None
        path = Path(expanded)
        return path.resolve() if path.exists() else None


@dataclass
class MountCollector:
    container_home: str = ""
    mounts: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    _seen_targets: set[str] = field(default_factory=set)

    def expand_target(self, target: str) -> str:
        if self.container_home and (target == "~" or target.startswith("~/")):
            return self.container_home + target[1:]
        return target

    def add(self, host_path: Path, container_path: str, mode: str = "ro") -> bool:
        container_path = self.expand_target(container_path)
        if container_path in self._seen_targets or not host_path.exists():
            return False
        self._seen_targets.add(container_path)
        self.mounts.append(f"{host_path}:{container_path}:{mode}")
        return True

    def add_ro(self, host_path: Path, container_path: str) -> bool:
        return self.add(host_path, container_path, "ro")

    def add_rw(self, host_path: Path, container_path: str) -> bool:
        return self.add(host_path, container_path, "rw")


class MountResolver:
    def resolve(self, entries: list[dict[str, Any]], collector: MountCollector, is_linux_host: bool) -> bool:
        matched = False
        for entry in entries:
            target = entry.get("target", "")
            mode = "rw" if entry.get("mode") == "rw" else "ro"

            if not is_linux_host and not target.startswith("~"):
                continue

            host_path: Path | None = None
            if "bin" in entry:
                bpath = HostLocator.find_command(entry["bin"])
                if entry.get("prefix"):
                    host_path = bpath.parent.parent if bpath and bpath.parent.name == "bin" else None
                else:
                    host_path = bpath
                    target = target or f"/opt/tools/bin/{entry['bin']}"
            elif "cmd" in entry:
                cmd_spec = entry["cmd"]
                if cmd_spec and HostLocator.find_command(cmd_spec[0]):
                    res = subprocess.run(cmd_spec, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
                    if res.returncode == 0 and res.stdout.strip():
                        host_path = HostLocator.resolve_path(res.stdout.strip())
            elif "host" in entry:
                host_path = HostLocator.resolve_path(entry["host"])

            if not host_path and entry.get("fallback"):
                fallbacks = entry["fallback"] if isinstance(entry["fallback"], list) else [entry["fallback"]]
                for fb in fallbacks:
                    host_path = HostLocator.resolve_path(fb)
                    if host_path:
                        break

            if host_path and target and collector.add(host_path, target, mode):
                matched = True
        return matched


class CachesResolver:
    def __init__(self, cache_root: Path) -> None:
        self.cache_root = cache_root

    def resolve(self, entries: list[dict[str, Any]], collector: MountCollector) -> bool:
        # Shared writable caches avoid re-downloading packages across envs without exposing host auth configs
        matched = False
        for entry in entries:
            host_spec = entry.get("host")
            host_dir = Path(os.path.expanduser(host_spec)) if host_spec else self.cache_root / entry["name"]
            host_dir.mkdir(parents=True, exist_ok=True)
            if collector.add_rw(host_dir.resolve(), entry["target"]):
                matched = True
                if entry.get("env"):
                    collector.env[entry["env"]] = collector.expand_target(entry["target"])
        return matched


class PresetRegistry:
    def __init__(
        self,
        paths: DboxPaths,
        mount_resolver: MountResolver | None = None,
        cache_resolver: CachesResolver | None = None,
    ) -> None:
        self.paths = paths
        self.mount_resolver = mount_resolver or MountResolver()
        self.cache_resolver = cache_resolver or CachesResolver(paths.cache_dir)

    def discover(self) -> dict[str, Path]:
        recipes: dict[str, Path] = {}
        for directory in (self.paths.builtin_presets_dir, self.paths.user_presets_dir):
            if not directory.is_dir():
                continue
            for p in sorted(directory.glob("*.json")):
                recipes[p.stem] = p
        return recipes

    def load_recipe(self, name: str) -> dict[str, Any] | None:
        path = self.discover().get(name)
        if not path:
            return None
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)

    def resolve_for_env(self, cfg: EnvConfig) -> MountCollector:
        collector = MountCollector(container_home=f"/home/{cfg.fingerprint.user}")

        is_linux_host = platform.system() == "Linux"
        auto_all = any(t in ("*", "all") for t in cfg.presets)
        requested = sorted(self.discover().keys()) if auto_all else cfg.presets

        for name in requested:
            recipe = self.load_recipe(name)
            if not recipe:
                if not is_linux_host:
                    Console.warn(f"Skipping host binary '{name}' on non-Linux host (incompatible ELF ABI).")
                    continue
                cmd_path = HostLocator.find_command(name)
                if cmd_path:
                    collector.add_ro(cmd_path, f"/opt/tools/bin/{name}")
                else:
                    Console.warn(f"Preset or binary '{name}' not found; skipping.")
                continue

            if recipe.get("requires_gpu") and not cfg.gpu:
                continue

            matched = self.mount_resolver.resolve(recipe.get("mounts", []), collector, is_linux_host)
            if not is_linux_host and not auto_all and not matched and recipe.get("caches"):
                Console.warn(f"Non-Linux host: mounting shared caches for '{name}' only (host binaries skipped).")

            # Only attach shared caches if the preset matched on Linux (or always on macOS)
            if matched or not is_linux_host:
                self.cache_resolver.resolve(recipe.get("caches", []), collector)
            if matched:
                collector.env.update({k: collector.expand_target(v) for k, v in recipe.get("env", {}).items()})
            elif is_linux_host and not auto_all:
                Console.warn(f"Preset '{name}' not detected on host; skipping.")

        for tool in cfg.tools:
            if not is_linux_host:
                Console.warn(f"Skipping host tool '{tool}' on non-Linux host.")
                continue
            self._resolve_adhoc_tool(tool, collector)

        return collector

    @staticmethod
    def _resolve_adhoc_tool(tool: str, collector: MountCollector) -> None:
        expanded = Path(os.path.expanduser(tool))
        if expanded.exists():
            real = expanded.resolve()
            target = (
                f"/opt/tools/{expanded.name}"
                if real.is_dir()
                else f"/opt/tools/bin/{expanded.name}"
            )
            collector.add_ro(real, target)
            return

        path = HostLocator.find_command(tool)
        if path:
            collector.add_ro(path, f"/opt/tools/bin/{tool}")
        else:
            Console.warn(f"Host tool '{tool}' not found; skipping.")
