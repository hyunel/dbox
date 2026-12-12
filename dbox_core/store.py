from __future__ import annotations

import json
import os
import shlex
import shutil
import stat
from abc import ABC
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .models import BindingEntry, DboxError, EnvConfig


@dataclass(frozen=True)
class DboxPaths:
    project_dir: Path
    root: Path
    base_image: str = "dbox-base:latest"

    @classmethod
    def default(cls) -> DboxPaths:
        project_dir = Path(__file__).resolve().parent.parent
        root = Path(os.environ.get("DBOX_HOME", Path.home() / ".dbox")).expanduser()
        return cls(project_dir=project_dir, root=root)

    @property
    def envs_dir(self) -> Path:
        return self.root / "envs"

    @property
    def bin_dir(self) -> Path:
        return self.root / "bin"

    @property
    def cache_dir(self) -> Path:
        return self.root / "cache"

    @property
    def user_toolchains_dir(self) -> Path:
        return self.root / "toolchains"

    @property
    def builtin_toolchains_dir(self) -> Path:
        return self.project_dir / "toolchains"

    @property
    def bindings_file(self) -> Path:
        return self.root / "bindings.json"

    @property
    def dockerfile(self) -> Path:
        return self.project_dir / "Dockerfile"

    def ensure_all(self) -> None:
        self.envs_dir.mkdir(parents=True, exist_ok=True)
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.user_toolchains_dir.mkdir(parents=True, exist_ok=True)


class BaseStore(ABC):
    def __init__(self, paths: DboxPaths) -> None:
        self.paths = paths

    @staticmethod
    def _read_json(path: Path) -> Any:
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)

    @staticmethod
    def _write_json(path: Path, payload: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
            f.write("\n")


class EnvStore(BaseStore):
    def env_dir(self, name: str) -> Path:
        return self.paths.envs_dir / name

    def config_path(self, name: str) -> Path:
        return self.env_dir(name) / "env.json"

    def home_dir(self, name: str) -> Path:
        return self.env_dir(name) / "home"

    def etc_dir(self, name: str) -> Path:
        return self.env_dir(name) / "etc"

    def run_dir(self, name: str) -> Path:
        return self.env_dir(name) / "run"

    def machine_id_path(self, name: str) -> Path:
        return self.etc_dir(name) / "machine-id"

    def exists(self, name: str) -> bool:
        return self.config_path(name).exists()

    def load(self, name: str) -> EnvConfig:
        if not self.exists(name):
            raise DboxError(f"Environment '{name}' does not exist. Run `dbox create {name}` first.")
        data = self._read_json(self.config_path(name))
        return EnvConfig.from_dict(data, default_image=self.paths.base_image)

    def save(self, cfg: EnvConfig) -> None:
        self.home_dir(cfg.name).mkdir(parents=True, exist_ok=True)
        self.etc_dir(cfg.name).mkdir(parents=True, exist_ok=True)
        self.run_dir(cfg.name).mkdir(parents=True, exist_ok=True)
        self.machine_id_path(cfg.name).write_text(cfg.fingerprint.machine_id + "\n", encoding="utf-8")
        self._write_json(self.config_path(cfg.name), cfg.to_dict())

    def delete(self, name: str) -> None:
        target = self.env_dir(name)
        if target.exists():
            shutil.rmtree(target)

    def list_names(self) -> list[str]:
        if not self.paths.envs_dir.exists():
            return []
        return sorted(
            d.name for d in self.paths.envs_dir.iterdir() if d.is_dir() and (d / "env.json").exists()
        )


class BindingStore(BaseStore):
    def load_all(self) -> dict[str, BindingEntry]:
        if not self.paths.bindings_file.exists():
            return {}
        raw: dict[str, dict[str, Any]] = self._read_json(self.paths.bindings_file)
        return {alias: BindingEntry.from_dict(alias, meta) for alias, meta in raw.items()}

    def save_all(self, bindings: dict[str, BindingEntry]) -> None:
        self.paths.ensure_all()
        raw = {alias: entry.to_dict() for alias, entry in bindings.items()}
        self._write_json(self.paths.bindings_file, raw)
        self.sync_shims(bindings)

    def bind(self, alias: str, env_name: str, real_cmd: list[str] | None = None) -> BindingEntry:
        BindingEntry.validate_alias(alias)
        bindings = self.load_all()
        if alias in bindings:
            entry = bindings[alias]
            if env_name not in entry.envs:
                entry.envs.append(env_name)
            if real_cmd:
                entry.command = real_cmd
        else:
            entry = BindingEntry(alias=alias, envs=[env_name], command=real_cmd or [alias])
            bindings[alias] = entry
        self.save_all(bindings)
        return entry

    def unbind(self, alias: str, env_name: str | None = None) -> BindingEntry | None:
        bindings = self.load_all()
        if alias not in bindings:
            raise DboxError(f"No binding found for '{alias}'.")
        entry = bindings[alias]
        remaining: BindingEntry | None = None
        if env_name:
            if env_name not in entry.envs:
                raise DboxError(f"'{alias}' is not bound to environment '{env_name}'.")
            entry.envs.remove(env_name)
            if entry.last_env == env_name:
                entry.last_env = ""
            if entry.envs:
                remaining = entry
            else:
                del bindings[alias]
        else:
            del bindings[alias]
        self.save_all(bindings)
        return remaining

    def remove_env(self, env_name: str) -> None:
        bindings = self.load_all()
        changed = False
        for alias in list(bindings.keys()):
            entry = bindings[alias]
            if env_name in entry.envs:
                entry.envs.remove(env_name)
                if entry.last_env == env_name:
                    entry.last_env = ""
                changed = True
                if not entry.envs:
                    del bindings[alias]
        if changed:
            self.save_all(bindings)

    def record_last_env(self, alias: str, env_name: str) -> None:
        bindings = self.load_all()
        entry = bindings.get(alias)
        if not entry or entry.last_env == env_name:
            return
        entry.last_env = env_name
        raw = {a: e.to_dict() for a, e in bindings.items()}
        self._write_json(self.paths.bindings_file, raw)

    def sync_shims(self, bindings: dict[str, BindingEntry]) -> None:
        self.paths.bin_dir.mkdir(parents=True, exist_ok=True)
        dbox_bin = shutil.which("dbox") or str(Path.home() / ".local" / "bin" / "dbox")

        for existing in self.paths.bin_dir.iterdir():
            if existing.is_file() and existing.name not in bindings:
                existing.unlink()

        for alias in bindings:
            shim = self.paths.bin_dir / alias
            content = (
                "#!/usr/bin/env bash\n"
                f'exec {shlex.quote(dbox_bin)} _dispatch {shlex.quote(alias)} "$@"\n'
            )
            shim.write_text(content, encoding="utf-8")
            shim.chmod(shim.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
