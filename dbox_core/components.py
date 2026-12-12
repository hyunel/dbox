from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .models import Console, DboxError, EnvConfig
from .store import DboxPaths


@dataclass
class ComponentAttachment:
    mounts: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    enable_gui: bool = False
    image_override: str | None = None


class ComponentRegistry:
    def __init__(self, paths: DboxPaths) -> None:
        self.paths = paths
        self.builtin_dir = paths.project_dir / "components"
        self.user_dir = paths.root / "components-custom"
        self.installed_root = paths.root / "components"

    def discover(self) -> dict[str, Path]:
        found: dict[str, Path] = {}
        for root in (self.builtin_dir, self.user_dir):
            if not root.is_dir():
                continue
            for meta in sorted(root.glob("*/component.json")):
                found[meta.parent.name] = meta.parent
        return found

    def load_meta(self, name: str) -> tuple[Path, dict[str, Any]]:
        comp_dir = self.discover().get(name)
        if not comp_dir:
            raise DboxError(f"Unknown component '{name}'. Run `dbox component ls` to see available components.")
        with (comp_dir / "component.json").open("r", encoding="utf-8") as f:
            return comp_dir, json.load(f)

    def install_dir(self, name: str) -> Path:
        return self.installed_root / name

    def is_installed(self, name: str) -> bool:
        return (self.install_dir(name) / ".installed").exists()

    def install(self, name: str, engine_build_cb: Any) -> None:
        src_dir, meta = self.load_meta(name)
        dest_dir = self.install_dir(name)
        dest_dir.mkdir(parents=True, exist_ok=True)

        script = src_dir / meta.get("install_script", "install.sh")
        if script.exists():
            env = {**os.environ, "DBOX_COMPONENT_DIR": str(dest_dir), "DBOX_COMPONENT_SRC": str(src_dir)}
            res = subprocess.run(["bash", str(script)], env=env)
            if res.returncode != 0:
                raise DboxError(f"Component '{name}' install script failed.", res.returncode)

        if meta.get("image_tag") and (src_dir / "Dockerfile").exists():
            Console.info(f"Building component runtime layer '{meta['image_tag']}' ...")
            engine_build_cb(src_dir, meta["image_tag"])

        (dest_dir / ".installed").write_text("ok\n", encoding="utf-8")

    def remove(self, name: str, engine_rmi_cb: Any) -> None:
        _, meta = self.load_meta(name)
        dest_dir = self.install_dir(name)
        if dest_dir.exists():
            shutil.rmtree(dest_dir)
        if meta.get("image_tag"):
            engine_rmi_cb(meta["image_tag"])

    def resolve_for_env(self, cfg: EnvConfig, image_exists_cb: Any) -> ComponentAttachment:
        att = ComponentAttachment()
        for name in self.discover():
            if not self.is_installed(name):
                continue
            _, meta = self.load_meta(name)
            if not meta.get("auto_attach", False):
                continue
            dest_dir = self.install_dir(name)
            for m in meta.get("mounts", []):
                host_path = (dest_dir / m["src"]).resolve()
                if host_path.exists():
                    mode = m.get("mode", "ro")
                    att.mounts.append(f"{host_path}:{m['target']}:{mode}")
            att.env.update(meta.get("env", {}))
            if meta.get("gui"):
                att.enable_gui = True
            if meta.get("image_tag") and cfg.image == self.paths.base_image and image_exists_cb(meta["image_tag"]):
                att.image_override = meta["image_tag"]
        return att
