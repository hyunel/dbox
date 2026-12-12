from __future__ import annotations

import os
import sys

from rich import box
from rich.console import Console as RichConsole
from rich.table import Table

from .models import DboxError
from .runtime import AppContainerRunner, NetworkAnchorRunner
from .store import BindingStore, EnvStore


class EnvPicker:
    def __init__(self, env_store: EnvStore, anchor: NetworkAnchorRunner) -> None:
        self.env_store = env_store
        self.anchor = anchor

    def select(self, alias: str, envs: list[str], default_env: str = "") -> str:
        override = os.environ.get("DBOX_ENV")
        if override:
            if override in envs:
                return override
            raise DboxError(
                f"DBOX_ENV='{override}' is not among bound envs for '{alias}': {', '.join(envs)}"
            )

        # Read/write /dev/tty directly so piped stdin/stdout remains intact
        try:
            tty_in = open("/dev/tty", "r", encoding="utf-8")
            tty_out = open("/dev/tty", "w", encoding="utf-8")
        except OSError as exc:
            raise DboxError(
                f"'{alias}' is bound to multiple envs ({', '.join(envs)}), "
                "but no TTY is available. Set DBOX_ENV=<name> to select one."
            ) from exc

        tty = RichConsole(file=tty_out, force_terminal=True)
        try:
            table = Table(
                title=f"[bold cyan][dbox][/bold cyan] Select environment for [bold]{alias}[/bold]",
                title_justify="left",
                box=box.ROUNDED,
                border_style="dim",
                header_style="bold dim",
            )
            table.add_column("#", style="bold yellow", justify="right")
            table.add_column("ENV", style="bold")
            table.add_column("TZ")
            table.add_column("LANG")
            table.add_column("PROXY", style="dim")

            default_idx = (envs.index(default_env) + 1) if default_env in envs else 1
            for idx, name in enumerate(envs, 1):
                cfg = self.env_store.load(name)
                dot = "[green]●[/green]" if self.anchor.is_running(name) else "[dim]○[/dim]"
                num = f"*{idx}" if idx == default_idx else str(idx)
                table.add_row(num, f"{dot} {name}", cfg.locale.tz, cfg.locale.lang, cfg.proxy.raw)

            tty.print()
            tty.print(table)
            default_name = envs[default_idx - 1]
            while True:
                tty.print(f"[dim]Choice [1-{len(envs)}, default {default_idx} ({default_name}), q to cancel]:[/dim] ", end="")
                tty_out.flush()
                line = tty_in.readline()
                if not line:
                    sys.exit(130)
                ans = line.strip().lower()
                if ans in ("q", "quit"):
                    sys.exit(130)
                if ans == "":
                    return default_name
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

    def dispatch(self, alias: str, extra_args: list[str]) -> int:
        bindings = self.binding_store.load_all()
        entry = bindings.get(alias)
        if not entry or not entry.envs:
            raise DboxError(f"No binding found for '{alias}'.")
        chosen = entry.envs[0] if len(entry.envs) == 1 else self.picker.select(alias, entry.envs, entry.last_env)
        self.binding_store.record_last_env(alias, chosen)
        return self.app_runner.run(chosen, list(entry.command) + list(extra_args))
