from __future__ import annotations

import os
import sys

from .models import DboxError
from .runtime import AppContainerRunner, NetworkAnchorRunner
from .store import BindingStore, EnvStore


class EnvPicker:
    def __init__(self, env_store: EnvStore, anchor: NetworkAnchorRunner) -> None:
        self.env_store = env_store
        self.anchor = anchor

    def select(self, alias: str, envs: list[str]) -> str:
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

        try:
            tty_out.write(
                f"\n\033[1;36m[dbox]\033[0m Select environment for '\033[1m{alias}\033[0m':\n"
            )
            for idx, name in enumerate(envs, 1):
                cfg = self.env_store.load(name)
                state = "●" if self.anchor.is_running(name) else "○"
                tty_out.write(
                    f"  \033[1;33m{idx})\033[0m {state} \033[1m{name:<14}\033[0m "
                    f"tz={cfg.locale.tz:<19} lang={cfg.locale.lang:<11} "
                    f"proxy={cfg.proxy.raw}\n"
                )
            while True:
                tty_out.write(f"Choice [1-{len(envs)}, default 1, q to cancel]: ")
                tty_out.flush()
                line = tty_in.readline()
                if not line:
                    sys.exit(130)
                ans = line.strip().lower()
                if ans in ("q", "quit"):
                    sys.exit(130)
                if ans == "":
                    return envs[0]
                if ans.isdigit():
                    n = int(ans)
                    if 1 <= n <= len(envs):
                        return envs[n - 1]
                if ans in envs:
                    return ans
                tty_out.write("Invalid selection, try again.\n")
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
        chosen = entry.envs[0] if len(entry.envs) == 1 else self.picker.select(alias, entry.envs)
        return self.app_runner.run(chosen, list(entry.command) + list(extra_args))
