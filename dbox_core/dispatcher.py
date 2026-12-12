from __future__ import annotations

import os
import sys

from rich import box
from rich.console import Console as RichConsole
from rich.table import Table

from .models import DboxError
from .presets import HostLocator
from .runtime import AppContainerRunner, NetworkAnchorRunner
from .store import BindingStore, EnvStore

HOST_ENV = "host"


class EnvPicker:
    def __init__(self, env_store: EnvStore, anchor: NetworkAnchorRunner) -> None:
        self.env_store = env_store
        self.anchor = anchor

    def select(self, alias: str, envs: list[str], default_env: str = "") -> str:
        override = os.environ.get("DBOX_ENV")
        if override:
            if override in envs:
                return override
            if override.lower() in (HOST_ENV, "none", "direct"):
                return HOST_ENV
            raise DboxError(
                f"DBOX_ENV='{override}' is not among bound envs for '{alias}': {', '.join(envs)}, {HOST_ENV}"
            )

        # Read/write /dev/tty directly so piped stdin/stdout remains intact
        try:
            tty_in = open("/dev/tty", "r", encoding="utf-8")
            tty_out = open("/dev/tty", "w", encoding="utf-8")
        except OSError as exc:
            raise DboxError(
                f"'{alias}' is bound to multiple envs ({', '.join(envs)}), "
                "but no TTY is available. Set DBOX_ENV=<name|host> to select one."
            ) from exc

        tty = RichConsole(file=tty_out, force_terminal=True)
        try:
            if default_env == HOST_ENV:
                default_idx, default_name = 0, HOST_ENV
            elif default_env in envs:
                default_idx, default_name = envs.index(default_env) + 1, default_env
            else:
                default_idx, default_name = 1, envs[0]

            table = Table(
                title=f"[bold cyan][dbox][/bold cyan] Select environment for [bold]{alias}[/bold]",
                title_justify="left",
                box=box.ROUNDED,
                border_style="dim",
                header_style="bold dim",
                collapse_padding=True,
            )
            table.add_column("#", style="bold yellow", justify="right", no_wrap=True)
            table.add_column("ENV", style="bold", no_wrap=True)
            table.add_column("TZ")
            table.add_column("LANG")
            table.add_column("PROXY", style="dim")

            for idx, name in enumerate(envs, 1):
                cfg = self.env_store.load(name)
                dot = "[green]●[/green]" if self.anchor.is_running(name) else "[dim]○[/dim]"
                num = f"*{idx}" if idx == default_idx else str(idx)
                table.add_row(num, f"{dot} {name}", cfg.locale.tz, cfg.locale.lang, cfg.proxy.raw)
            host_num = "*0" if default_idx == 0 else "0"
            table.add_row(host_num, "[dim]◇ host[/dim]", "[dim]-[/dim]", "[dim]-[/dim]", "[dim]direct (no dbox)[/dim]")

            tty.print()
            tty.print(table)
            while True:
                tty.print(f"[dim]Choice [0-{len(envs)}, default {default_idx} ({default_name}), q to cancel]:[/dim] ", end="")
                tty_out.flush()
                line = tty_in.readline()
                if not line:
                    sys.exit(130)
                ans = line.strip().lower()
                if ans in ("q", "quit"):
                    sys.exit(130)
                if ans == "":
                    return default_name
                if ans == "0" or (ans in (HOST_ENV, "none", "direct") and ans not in envs):
                    return HOST_ENV
                if ans.isdigit() and 1 <= int(ans) <= len(envs):
                    return envs[int(ans) - 1]
                if ans in envs:
                    return ans
                tty.print("[red]Invalid selection, try again.[/red]")
        except KeyboardInterrupt:
            tty_out.write("\n")
            sys.exit(130)
        finally:
            tty_in.close()
            tty_out.close()


class CommandDispatcher:
    def __init__(
        self,
        binding_store: BindingStore,
        picker: EnvPicker,
        app_runner: AppContainerRunner,
    ) -> None:
        self.binding_store = binding_store
        self.picker = picker
        self.app_runner = app_runner

    def _run_on_host(self, command: list[str]) -> int:
        exe = command[0]
        if "/" in exe:
            target = exe
        else:
            found = HostLocator.find_command(exe, exclude_dir=self.binding_store.paths.bin_dir)
            if not found:
                raise DboxError(f"Host command '{exe}' not found in PATH.")
            target = str(found)
        os.execv(target, command)

    def dispatch(self, alias: str, extra_args: list[str]) -> int:
        bindings = self.binding_store.load_all()
        entry = bindings.get(alias)
        if not entry or not entry.envs:
            raise DboxError(f"No binding found for '{alias}'.")
        override = os.environ.get("DBOX_ENV", "").lower()
        if override in (HOST_ENV, "none", "direct"):
            chosen = HOST_ENV
        elif len(entry.envs) == 1:
            chosen = entry.envs[0]
        else:
            chosen = self.picker.select(alias, entry.envs, entry.last_env)
        self.binding_store.record_last_env(alias, chosen)
        full_cmd = list(entry.command) + list(extra_args)
        if chosen == HOST_ENV:
            return self._run_on_host(full_cmd)
        return self.app_runner.run(chosen, full_cmd)
