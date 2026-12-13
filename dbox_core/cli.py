from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from rich import box
from rich.syntax import Syntax
from rich.table import Table

from .components import ComponentRegistry
from .dispatcher import CommandDispatcher, EnvPicker
from .models import Console, DboxError, EnvConfig
from .runtime import AppContainerRunner, ContainerEngine, NetworkAnchorRunner, UnixSocketProxyTransport
from .store import BindingStore, DboxPaths, EnvStore
from .presets import PresetRegistry


class DboxApp:
    def __init__(self, paths: DboxPaths | None = None) -> None:
        self.paths = paths or DboxPaths.default()
        self.engine = ContainerEngine()
        self.env_store = EnvStore(self.paths)
        self.binding_store = BindingStore(self.paths)
        self.presets = PresetRegistry(self.paths)
        self.components = ComponentRegistry(self.paths)
        self.anchor = NetworkAnchorRunner(self.paths, self.engine, self.env_store)
        self.app_runner = AppContainerRunner(
            self.paths, self.engine, self.env_store, self.anchor, self.presets, self.components
        )
        self.dispatcher = CommandDispatcher(self.binding_store, EnvPicker(self.env_store, self.anchor), self.app_runner)

    def run(self, argv: list[str] | None = None) -> int:
        argv = sys.argv[1:] if argv is None else argv
        try:
            # Bypass argparse for bound shims so flags like --help/--version forward verbatim
            if len(argv) >= 2 and argv[0] == "_dispatch":
                return self.dispatcher.dispatch(argv[1], argv[2:])
            if len(argv) == 4 and argv[0] == "_bridge":
                UnixSocketProxyTransport.serve_bridge(argv[1], argv[2], int(argv[3]))
                return 0
            args = self._build_parser().parse_args(self._normalize_argv(argv))
            rc = args.handler(args)
            return rc if isinstance(rc, int) else 0
        except DboxError as err:
            Console.error(err.message)
            return err.exit_code

    @staticmethod
    def _normalize_argv(argv: list[str]) -> list[str]:
        # Allow `--preset -name` without requiring `--preset=-name`
        out: list[str] = []
        i = 0
        while i < len(argv):
            if argv[i] == "--preset" and i + 1 < len(argv) and argv[i + 1].startswith("-") and not argv[i + 1].startswith("--"):
                out.append(f"--preset={argv[i + 1]}")
                i += 2
            else:
                out.append(argv[i])
                i += 1
        return out

    @staticmethod
    def _print_table(headers: list[tuple[str, str]], rows: list[list[str]]) -> None:
        table = Table(
            box=box.SIMPLE_HEAVY,
            header_style="bold cyan",
            show_edge=False,
            pad_edge=False,
            collapse_padding=True,
        )
        for idx, (title, style) in enumerate(headers):
            table.add_column(title, style=style or None, no_wrap=(idx == 0))
        for row in rows:
            table.add_row(*row)
        Console.out.print(table)

    def _cmd_init(self, args: argparse.Namespace) -> None:
        self.paths.ensure_all()
        if not self.paths.dockerfile.exists():
            raise DboxError(f"Dockerfile not found at {self.paths.dockerfile}")
        Console.info(f"Building '{self.paths.base_image}' via {self.engine.binary} ...")
        self.engine.build(self.paths.project_dir, self.paths.base_image, args.no_cache, args.build_arg)
        Console.info(f"Base image '{self.paths.base_image}' is ready.")

    def _cmd_install_shell(self, args: argparse.Namespace) -> None:
        self.paths.ensure_all()
        init_script = self.paths.root / "shell-init.sh"
        init_script.write_text(
            'case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) export PATH="$HOME/.local/bin:$PATH" ;; esac\n'
            'mkdir -p "$HOME/.dbox/bin"\n'
            '_dbox_new="$HOME/.dbox/bin"\n'
            '_dbox_old="$PATH:"\n'
            'while [ -n "$_dbox_old" ]; do\n'
            '    _dbox_dir="${_dbox_old%%:*}"\n'
            '    _dbox_old="${_dbox_old#*:}"\n'
            '    [ -n "$_dbox_dir" ] && [ "$_dbox_dir" != "$HOME/.dbox/bin" ] && _dbox_new="$_dbox_new:$_dbox_dir"\n'
            'done\n'
            'export PATH="$_dbox_new"\n'
            'unset _dbox_new _dbox_old _dbox_dir\n',
            encoding="utf-8",
        )
        shell_name = args.shell or Path(os.environ.get("SHELL", "/bin/bash")).name
        rc_file = Path.home() / (".zshrc" if "zsh" in shell_name else ".bashrc")
        source_line = '[ -f "$HOME/.dbox/shell-init.sh" ] && source "$HOME/.dbox/shell-init.sh"'
        existing = rc_file.read_text(encoding="utf-8") if rc_file.exists() else ""
        if "shell-init.sh" not in existing:
            with rc_file.open("a", encoding="utf-8") as f:
                f.write(f"\n# dbox\n{source_line}\n")
            Console.info(f"Added shell integration to {rc_file}. Run: source {rc_file}")
        else:
            Console.info(f"Shell integration already present in {rc_file}.")

    def _cmd_create(self, args: argparse.Namespace) -> None:
        self.paths.ensure_all()
        EnvConfig.validate_name(args.name)
        if self.env_store.exists(args.name):
            raise DboxError(f"Environment '{args.name}' already exists. Use `dbox set {args.name}` to modify it.")
        cfg = EnvConfig(name=args.name, image=self.paths.base_image)
        cfg.apply_cli_args(args, sorted(self.presets.discover().keys()))
        self.env_store.save(cfg)
        Console.info(f"Created env '{cfg.name}' (tz={cfg.locale.tz}, lang={cfg.locale.lang}, proxy={cfg.proxy.raw})")

    def _cmd_set(self, args: argparse.Namespace) -> None:
        cfg = self.env_store.load(args.name)
        cfg.apply_cli_args(args, sorted(self.presets.discover().keys()))
        self.env_store.save(cfg)
        if self.anchor.is_running(cfg.name):
            self.anchor.restart(cfg)
        Console.info(f"Updated env '{cfg.name}'.")

    def _cmd_show(self, args: argparse.Namespace) -> None:
        cfg = self.env_store.load(args.name)
        out = {**cfg.to_dict(), "_status": "running" if self.anchor.is_running(cfg.name) else "stopped", "_home_dir": str(self.env_store.home_dir(cfg.name))}
        text = json.dumps(out, indent=2, ensure_ascii=False)
        if sys.stdout.isatty():
            Console.out.print(Syntax(text, "json", theme="monokai", background_color="default"))
        else:
            print(text)

    def _cmd_ls(self, _args: argparse.Namespace) -> None:
        names = self.env_store.list_names()
        if not names:
            Console.info("No environments configured. Create one with: dbox create <name> --tz ... --proxy ...")
            return
        bindings = self.binding_store.load_all()
        rows = []
        for name in names:
            cfg = self.env_store.load(name)
            dot = "[green]●[/green]" if self.anchor.is_running(name) else "[dim]○[/dim]"
            bound = ", ".join(a for a, e in bindings.items() if name in e.envs) or "[dim]-[/dim]"
            rows.append([f"{dot} {name}", cfg.locale.tz, cfg.locale.lang, cfg.proxy.raw, bound])
        self._print_table(
            [("ENV", "bold"), ("TZ", ""), ("LANG", ""), ("PROXY", "dim"), ("BOUND CMDS", "yellow")],
            rows,
        )

    def _cmd_rm(self, args: argparse.Namespace) -> None:
        cfg = self.env_store.load(args.name)
        self.anchor.stop(args.name)
        self.binding_store.remove_env(args.name)
        self.env_store.delete(args.name)
        custom_img = f"dbox-env-{args.name}:latest"
        if cfg.image == custom_img or self.engine.image_exists(custom_img):
            self.engine.rmi_force(custom_img)
        Console.info(f"Removed environment '{args.name}'.")

    def _cmd_start(self, args: argparse.Namespace) -> None:
        self.anchor.ensure_started(self.env_store.load(args.name))
        Console.info(f"Started '{args.name}'.")

    def _cmd_stop(self, args: argparse.Namespace) -> None:
        if args.all:
            for name in self.env_store.list_names():
                self.anchor.stop(name)
            Console.info("Stopped all environments.")
            return
        if not args.name:
            raise DboxError("Specify an environment name or --all.")
        self.env_store.load(args.name)
        self.anchor.stop(args.name)
        Console.info(f"Stopped '{args.name}'.")

    def _cmd_restart(self, args: argparse.Namespace) -> None:
        self.anchor.restart(self.env_store.load(args.name))
        Console.info(f"Restarted '{args.name}'.")

    def _cmd_run(self, args: argparse.Namespace) -> int:
        cmd = args.command[1:] if args.command and args.command[0] == "--" else args.command
        return self.app_runner.run(args.name, cmd or ["/bin/bash"], args.workdir, args.no_cwd, args.root)

    def _cmd_shell(self, args: argparse.Namespace) -> int:
        return self.app_runner.run(args.name, ["/bin/bash"], args.workdir, args.no_cwd, args.root)

    def _cmd_customize(self, args: argparse.Namespace) -> None:
        Console.info(f"Saved! Env '{args.name}' now uses '{self.app_runner.customize(args.name)}'.")

    def _cmd_presets(self, _args: argparse.Namespace) -> None:
        recipes = self.presets.discover()
        if not recipes:
            Console.info(f"No presets found. Add JSON files in {self.paths.user_presets_dir}")
            return
        rows = []
        for name, path in sorted(recipes.items()):
            data = self.presets.load_recipe(name) or {}
            src = "[green]user[/green]" if path.parent == self.paths.user_presets_dir else "[dim]builtin[/dim]"
            caches = ", ".join(c["name"] for c in data.get("caches", [])) or "[dim]-[/dim]"
            rows.append([name, src, caches, data.get("description", "")])
        self._print_table([("PRESET", "bold"), ("SOURCE", ""), ("CACHES", "cyan"), ("DESCRIPTION", "")], rows)
        Console.out.print(f"[dim]Custom presets:[/dim] {self.paths.user_presets_dir}\n[dim]Shared caches: [/dim] {self.paths.cache_dir}")

    def _cmd_component(self, args: argparse.Namespace) -> None:
        if args.action == "ls":
            discovered = self.components.discover()
            if not discovered:
                Console.info("No components available.")
                return
            rows = []
            for name in sorted(discovered):
                _, meta = self.components.load_meta(name)
                status = "[green]● installed[/green]" if self.components.is_installed(name) else "[dim]○ available[/dim]"
                rows.append([name, status, meta.get("description", "")])
            self._print_table([("COMPONENT", "bold"), ("STATUS", ""), ("DESCRIPTION", "")], rows)
            return
        if not args.name:
            raise DboxError(f"Specify a component name for `dbox component {args.action} <name>`.")
        if args.action == "install":
            self.components.install(args.name, self.engine.build)
            Console.info(f"Installed component '{args.name}'.")
        elif args.action == "rm":
            self.components.remove(args.name, self.engine.rmi_force)
            Console.info(f"Removed component '{args.name}'.")

    def _cmd_bind(self, args: argparse.Namespace) -> None:
        self.env_store.load(args.env)
        real_cmd = args.command[1:] if args.command and args.command[0] == "--" else args.command
        entry = self.binding_store.bind(args.alias, args.env, real_cmd or None)
        Console.info(f"Bound '{entry.alias}' -> {' '.join(entry.command)} in env(s): [{', '.join(entry.envs)}]")

    def _cmd_unbind(self, args: argparse.Namespace) -> None:
        if remaining := self.binding_store.unbind(args.alias, args.env):
            Console.info(f"Removed '{args.env}' from '{args.alias}'. Remaining: {', '.join(remaining.envs)}")
        else:
            Console.info(f"Removed binding '{args.alias}'.")

    def _cmd_bindings(self, _args: argparse.Namespace) -> None:
        bindings = self.binding_store.load_all()
        if not bindings:
            Console.info("No command bindings configured. Bind one with: dbox bind <cmd> <env>")
            return
        rows = [[a, " ".join(e.command), ", ".join(e.envs)] for a, e in sorted(bindings.items())]
        self._print_table([("COMMAND", "bold yellow"), ("EXEC", ""), ("ENVIRONMENTS", "cyan")], rows)

    @staticmethod
    def _parse_bool(value: str) -> bool:
        v = value.lower()
        if v in ("1", "true", "on", "yes"):
            return True
        if v in ("0", "false", "off", "no", "none"):
            return False
        raise argparse.ArgumentTypeError(f"Expected on/off (or true/false), got '{value}'.")

    @staticmethod
    def _add_env_flags(p: argparse.ArgumentParser) -> None:
        for flag, help_text in (
            ("--tz", "Timezone (e.g. America/Los_Angeles)"),
            ("--lang", "Locale (e.g. en_US.UTF-8)"),
            ("--language", "LANGUAGE override"),
            ("--proxy", "Upstream proxy (socks5://[user:pass@]host:port or 'none')"),
            ("--dns", "Custom DNS IP (or 'auto')"),
            ("--hostname", "Hostname fingerprint"),
            ("--user", "Username inside sandbox"),
            ("--machine-id", "32-hex /etc/machine-id fingerprint"),
            ("--mac", "MAC address fingerprint"),
            ("--cpus", "CPU core limit (0 to unset)"),
            ("--memory", "Memory limit (0 to unset)"),
            ("--shm-size", "/dev/shm size"),
            ("--image", "Container image"),
        ):
            p.add_argument(flag, help=help_text)
        p.add_argument("--socks-udp", choices=["udp", "tcp"], help="UDP relay mode")
        for flag, help_text in (
            ("--mount", "Extra bind mount (host:container[:ro])"),
            ("--preset", "Mount/env preset: <name>, -<name>, *, or none (see `dbox presets`)"),
            ("--tool", "Ad-hoc host command or path (read-only)"),
            ("--env", "Extra env var (KEY=VALUE)"),
        ):
            p.add_argument(flag, action="append", help=help_text)
        p.add_argument("--gui", nargs="?", const=True, default=None, type=DboxApp._parse_bool, metavar="on|off", help="X11/Wayland GUI (on/off)")
        p.add_argument("--gpu", nargs="?", const="all", default=None, metavar="all|0|none", help="NVIDIA GPU passthrough (all, 0, none)")
        p.add_argument("--mount-cwd", nargs="?", const=True, default=None, type=DboxApp._parse_bool, metavar="on|off", help="Auto-mount $PWD (on/off)")

    @staticmethod
    def _add_exec_flags(p: argparse.ArgumentParser) -> None:
        p.add_argument("name", help="Environment name")
        p.add_argument("-w", "--workdir", help="Host directory to mirror-mount")
        p.add_argument("--no-cwd", action="store_true", help="Do not mount working directory")
        p.add_argument("--root", action="store_true", help="Run as root inside sandbox")

    def _build_parser(self) -> argparse.ArgumentParser:
        parser = argparse.ArgumentParser(prog="dbox", description="Lightweight container sandbox & command router.")
        sub = parser.add_subparsers(dest="subcmd", required=True)

        p_init = sub.add_parser("init", help="Build base image")
        p_init.add_argument("--no-cache", action="store_true")
        p_init.add_argument("--build-arg", action="append", help="Docker build-arg (KEY=VALUE, e.g. APT_MIRROR=..., BASE_IMAGE=...)")
        p_init.set_defaults(handler=self._cmd_init)

        p_sh = sub.add_parser("install-shell", help="Configure PATH in ~/.bashrc or ~/.zshrc")
        p_sh.add_argument("--shell", choices=["bash", "zsh"])
        p_sh.set_defaults(handler=self._cmd_install_shell)

        for cmd_name, handler in (("create", self._cmd_create), ("set", self._cmd_set)):
            p = sub.add_parser(cmd_name, help=f"{cmd_name.capitalize()} environment")
            p.add_argument("name", help="Environment name")
            self._add_env_flags(p)
            if cmd_name == "set":
                p.add_argument("--clear-mounts", action="store_true")
                p.add_argument("--clear-tools", action="store_true")
                p.add_argument("--unset-env", action="append")
            p.set_defaults(handler=handler)

        for cmd_name, handler in (
            ("show", self._cmd_show), ("rm", self._cmd_rm),
            ("start", self._cmd_start), ("restart", self._cmd_restart),
            ("customize", self._cmd_customize),
        ):
            p = sub.add_parser(cmd_name, help=f"{cmd_name.capitalize()} environment")
            p.add_argument("name", help="Environment name")
            p.set_defaults(handler=handler)

        sub.add_parser("ls", help="List environments").set_defaults(handler=self._cmd_ls)
        sub.add_parser("presets", help="List mount & toolchain presets").set_defaults(handler=self._cmd_presets)
        sub.add_parser("bindings", help="List command bindings").set_defaults(handler=self._cmd_bindings)

        p_stop = sub.add_parser("stop", help="Stop environment(s)")
        p_stop.add_argument("name", nargs="?")
        p_stop.add_argument("--all", action="store_true")
        p_stop.set_defaults(handler=self._cmd_stop)

        p_run = sub.add_parser("run", help="Run command in environment")
        self._add_exec_flags(p_run)
        p_run.add_argument("command", nargs="*")
        p_run.set_defaults(handler=self._cmd_run)

        p_shell = sub.add_parser("shell", help="Open interactive shell")
        self._add_exec_flags(p_shell)
        p_shell.set_defaults(handler=self._cmd_shell)

        p_comp = sub.add_parser("component", help="Manage optional components (ls, install, rm)")
        p_comp.add_argument("action", choices=["ls", "install", "rm"])
        p_comp.add_argument("name", nargs="?")
        p_comp.set_defaults(handler=self._cmd_component)

        p_bind = sub.add_parser("bind", help="Bind command to environment")
        p_bind.add_argument("alias")
        p_bind.add_argument("env")
        p_bind.add_argument("command", nargs=argparse.REMAINDER)
        p_bind.set_defaults(handler=self._cmd_bind)

        p_unbind = sub.add_parser("unbind", help="Unbind command")
        p_unbind.add_argument("alias")
        p_unbind.add_argument("env", nargs="?")
        p_unbind.set_defaults(handler=self._cmd_unbind)

        return parser
