from __future__ import annotations

import glob
import json
import os
import platform
import shutil
import subprocess
from abc import ABC, abstractmethod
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

    def _add(self, host_path: Path, container_path: str, mode: str) -> bool:
        container_path = self.expand_target(container_path)
        if container_path in self._seen_targets or not host_path.exists():
            return False
        self._seen_targets.add(container_path)
        self.mounts.append(f"{host_path}:{container_path}:{mode}")
        return True

    def add_ro(self, host_path: Path, container_path: str) -> bool:
        return self._add(host_path, container_path, "ro")

    def add_rw(self, host_path: Path, container_path: str) -> bool:
        return self._add(host_path, container_path, "rw")


class BaseMountResolver(ABC):
    @abstractmethod
    def resolve(self, recipe: dict[str, Any], collector: MountCollector) -> bool:
        ...


class BinariesResolver(BaseMountResolver):
    def resolve(self, recipe: dict[str, Any], collector: MountCollector) -> bool:
        matched = False
        for name in recipe.get("bins", []):
            path = HostLocator.find_command(name)
            if path and collector.add_ro(path, f"/opt/tools/bin/{name}"):
                matched = True
        return matched


class DirectoriesResolver(BaseMountResolver):
    def resolve(self, recipe: dict[str, Any], collector: MountCollector) -> bool:
        matched = False
        for entry in recipe.get("dirs", []):
            host_dir = Path(os.path.expanduser(entry["host"])).resolve()
            add = collector.add_rw if entry.get("mode") == "rw" else collector.add_ro
            if host_dir.is_dir() and add(host_dir, entry["target"]):
                matched = True
        return matched


class FilesResolver(BaseMountResolver):
    def resolve(self, recipe: dict[str, Any], collector: MountCollector) -> bool:
        matched = False
        for entry in recipe.get("files", []):
            host_file = Path(os.path.expanduser(entry["host"])).resolve()
            add = collector.add_rw if entry.get("mode") == "rw" else collector.add_ro
            if host_file.is_file() and add(host_file, entry["target"]):
                matched = True
        return matched


class PrefixFromBinResolver(BaseMountResolver):
    def resolve(self, recipe: dict[str, Any], collector: MountCollector) -> bool:
        if "prefix_from_bin" not in recipe or "target" not in recipe:
            return False
        prefix: Path | None = None
        bpath = HostLocator.find_command(recipe["prefix_from_bin"])
        if bpath and bpath.parent.name == "bin":
            prefix = bpath.parent.parent
        if not prefix and recipe.get("fallback_glob"):
            candidates = sorted(
                glob.glob(os.path.expanduser(recipe["fallback_glob"])),
                reverse=True,
            )
            if candidates:
                prefix = Path(candidates[0]).resolve()
        return bool(prefix and prefix.is_dir() and collector.add_ro(prefix, recipe["target"]))


class CommandDirResolver(BaseMountResolver):
    def resolve(self, recipe: dict[str, Any], collector: MountCollector) -> bool:
        if "dir_from_cmd" not in recipe or "target" not in recipe:
            return False
        resolved: Path | None = None
        cmd_spec = recipe["dir_from_cmd"]
        if cmd_spec and HostLocator.find_command(cmd_spec[0]):
            res = subprocess.run(
                cmd_spec, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True
            )
            if res.returncode == 0 and res.stdout.strip():
                resolved = Path(res.stdout.strip()).resolve()
        if not resolved:
            for fb in recipe.get("fallback_dirs", []):
                cand = Path(os.path.expanduser(fb))
                if cand.is_dir():
                    resolved = cand.resolve()
                    break
        return bool(resolved and resolved.is_dir() and collector.add_ro(resolved, recipe["target"]))


class CachesResolver(BaseMountResolver):
    def __init__(self, cache_root: Path) -> None:
        self.cache_root = cache_root

    def resolve(self, recipe: dict[str, Any], collector: MountCollector) -> bool:
        # Shared writable caches avoid re-downloading packages across envs without exposing host auth configs
        matched = False
        for entry in recipe.get("caches", []):
            host_spec = entry.get("host")
            host_dir = (
                Path(os.path.expanduser(host_spec))
                if host_spec
                else self.cache_root / entry["name"]
            )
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
        resolvers: list[BaseMountResolver] | None = None,
        portable_resolvers: list[BaseMountResolver] | None = None,
        cache_resolver: CachesResolver | None = None,
    ) -> None:
        self.paths = paths
        self.resolvers: list[BaseMountResolver] = resolvers or [
            BinariesResolver(),
            DirectoriesResolver(),
            PrefixFromBinResolver(),
            CommandDirResolver(),
        ]
        self.portable_resolvers: list[BaseMountResolver] = portable_resolvers or [
            FilesResolver(),
        ]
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

            matched = any(resolver.resolve(recipe, collector) for resolver in self.portable_resolvers)
            if is_linux_host:
                matched = any(resolver.resolve(recipe, collector) for resolver in self.resolvers) or matched
            elif not auto_all and not matched:
                Console.warn(f"Non-Linux host: mounting shared caches for '{name}' only (host binaries skipped).")

            # Only attach shared caches if the preset matched on Linux (or always on macOS)
            if matched or not is_linux_host:
                self.cache_resolver.resolve(recipe, collector)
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
