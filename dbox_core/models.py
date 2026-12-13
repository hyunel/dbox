from __future__ import annotations

import argparse
import random
import re
import secrets
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from rich.console import Console as RichConsole
from rich.markup import escape


class DboxError(Exception):
    def __init__(self, message: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.message = message
        self.exit_code = exit_code


class Console:
    out = RichConsole()
    err = RichConsole(stderr=True)

    @classmethod
    def info(cls, msg: str) -> None:
        cls.err.print(f"[bold cyan][dbox][/bold cyan] {escape(msg)}")

    @classmethod
    def warn(cls, msg: str) -> None:
        cls.err.print(f"[bold yellow][dbox] warn:[/bold yellow] {escape(msg)}")

    @classmethod
    def error(cls, msg: str) -> None:
        cls.err.print(f"[bold red][dbox] error:[/bold red] {escape(msg)}")


@dataclass
class ProxyConfig:
    mode: str = "none"
    raw: str = "none"
    host: str = ""
    port: int = 0
    user: str = ""
    password: str = ""
    socks_udp: str = "udp"
    dns: str = ""

    @property
    def is_enabled(self) -> bool:
        return self.mode != "none"

    @classmethod
    def from_uri(cls, uri: str, socks_udp: str = "udp", dns: str = "") -> ProxyConfig:
        if not uri or uri.lower() == "none":
            return cls(socks_udp=socks_udp, dns=dns)
        u = urlparse(uri if "://" in uri else f"socks5://{uri}")
        if u.scheme not in ("socks5", "socks5h"):
            raise DboxError(f"Unsupported proxy scheme '{u.scheme}'. Use socks5://[user:pass@]host:port or 'none'.")
        if not u.hostname or not u.port:
            raise DboxError(f"Proxy must include host and port: '{uri}'.")
        return cls("socks5", uri, u.hostname, u.port, u.username or "", u.password or "", socks_udp, dns)


@dataclass
class LocaleConfig:
    tz: str = "UTC"
    lang: str = "en_US.UTF-8"
    language: str = "en_US:en"

    @staticmethod
    def derive_language(lang: str) -> str:
        base = lang.split(".")[0]
        short = base.split("_")[0]
        return f"{base}:{short}" if short != base else base


@dataclass
class FingerprintConfig:
    hostname: str
    user: str = "dev"
    machine_id: str = ""
    mac: str = ""
    cpus: str = ""
    memory: str = ""
    shm_size: str = "256m"

    MACHINE_ID_RE = re.compile(r"^[0-9a-fA-F]{32}$")
    MAC_RE = re.compile(r"^([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}$")

    @classmethod
    def generate(cls) -> FingerprintConfig:
        # 0x02 sets locally administered, unicast MAC bit
        mac = ":".join(f"{b:02x}" for b in [0x02] + [random.randint(0, 255) for _ in range(5)])
        return cls(hostname=f"ws-{secrets.token_hex(3)}", machine_id=secrets.token_hex(16), mac=mac)

    def set_machine_id(self, value: str) -> None:
        if not self.MACHINE_ID_RE.match(value):
            raise DboxError("--machine-id must be 32 hex characters.")
        self.machine_id = value.lower()

    def set_mac(self, value: str) -> None:
        if not self.MAC_RE.match(value):
            raise DboxError("--mac must be in format xx:xx:xx:xx:xx:xx.")
        self.mac = value.lower()


@dataclass
class EnvConfig:
    name: str
    image: str
    locale: LocaleConfig = field(default_factory=LocaleConfig)
    proxy: ProxyConfig = field(default_factory=ProxyConfig)
    fingerprint: FingerprintConfig = field(default_factory=FingerprintConfig.generate)
    mounts: list[str] = field(default_factory=list)
    presets: list[str] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    gui: bool = False
    gpu: str = ""
    mount_cwd: bool = True

    NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,47}$")

    @classmethod
    def validate_name(cls, name: str) -> None:
        if not cls.NAME_RE.match(name):
            raise DboxError(f"Invalid environment name '{name}'. Use letters, digits, '.', '_', '-'.")

    @classmethod
    def from_dict(cls, data: dict[str, Any], default_image: str) -> EnvConfig:
        lang = data.get("lang", "en_US.UTF-8")
        return cls(
            name=data["name"],
            image=data.get("image", default_image),
            locale=LocaleConfig(
                tz=data.get("tz", "UTC"),
                lang=lang,
                language=data.get("language", LocaleConfig.derive_language(lang)),
            ),
            proxy=ProxyConfig.from_uri(data.get("proxy", "none"), data.get("socks_udp", "udp"), data.get("dns", "")),
            fingerprint=FingerprintConfig(
                hostname=data.get("hostname", f"ws-{secrets.token_hex(3)}"),
                user=data.get("user", "dev"),
                machine_id=data.get("machine_id", secrets.token_hex(16)),
                mac=data.get("mac", ""),
                cpus=data.get("cpus", ""),
                memory=data.get("memory", ""),
                shm_size=data.get("shm_size", "256m"),
            ),
            mounts=list(data.get("mounts", [])),
            presets=list(data.get("presets", data.get("toolchains", []))),
            tools=list(data.get("tools", [])),
            env=dict(data.get("env", {})),
            gui=bool(data.get("gui", False)),
            gpu=str(data.get("gpu", "")),
            mount_cwd=bool(data.get("mount_cwd", True)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "image": self.image,
            "tz": self.locale.tz,
            "lang": self.locale.lang,
            "language": self.locale.language,
            "proxy": self.proxy.raw,
            "socks_udp": self.proxy.socks_udp,
            "dns": self.proxy.dns,
            "hostname": self.fingerprint.hostname,
            "user": self.fingerprint.user,
            "machine_id": self.fingerprint.machine_id,
            "mac": self.fingerprint.mac,
            "cpus": self.fingerprint.cpus,
            "memory": self.fingerprint.memory,
            "shm_size": self.fingerprint.shm_size,
            "mounts": list(self.mounts),
            "presets": list(self.presets),
            "tools": list(self.tools),
            "env": dict(self.env),
            "gui": self.gui,
            "gpu": self.gpu,
            "mount_cwd": self.mount_cwd,
        }

    def apply_cli_args(self, args: argparse.Namespace, available_presets: list[str] | None = None) -> None:
        if args.tz is not None:
            self.locale.tz = args.tz
        if args.lang is not None:
            self.locale.lang = args.lang
            if args.language is None:
                self.locale.language = LocaleConfig.derive_language(args.lang)
        if args.language is not None:
            self.locale.language = args.language
        if args.proxy is not None:
            self.proxy = ProxyConfig.from_uri(args.proxy, self.proxy.socks_udp, self.proxy.dns)
        if args.socks_udp is not None:
            self.proxy.socks_udp = args.socks_udp
        if args.dns is not None:
            self.proxy.dns = "" if args.dns.lower() == "auto" else args.dns
        if args.machine_id is not None:
            self.fingerprint.set_machine_id(args.machine_id)
        if args.mac is not None:
            self.fingerprint.set_mac(args.mac)

        for field_name in ("hostname", "user", "shm_size"):
            val = getattr(args, field_name)
            if val is not None:
                setattr(self.fingerprint, field_name, val)
        for field_name in ("cpus", "memory"):
            val = getattr(args, field_name)
            if val is not None:
                setattr(self.fingerprint, field_name, "" if val == "0" else val)
        for field_name in ("image", "gui", "mount_cwd"):
            val = getattr(args, field_name)
            if val is not None:
                setattr(self, field_name, val)
        if args.gpu is not None:
            self.gpu = "" if args.gpu.lower() in ("none", "off", "false", "") else args.gpu

        if getattr(args, "clear_mounts", False):
            self.mounts.clear()
        if getattr(args, "clear_tools", False):
            self.presets.clear()
            self.tools.clear()
        for item in args.preset or []:
            if item.lower() == "none":
                self.presets.clear()
            elif item.startswith("-"):
                if any(p in ("*", "all") for p in self.presets):
                    self.presets = list(available_presets or [])
                name = item[1:]
                if name in self.presets:
                    self.presets.remove(name)
            elif item in ("*", "all"):
                self.presets = ["*"]
            else:
                if any(p in ("*", "all") for p in self.presets):
                    self.presets.clear()
                if item not in self.presets:
                    self.presets.append(item)
        for arg_name, target in (("mount", self.mounts), ("tool", self.tools)):
            for item in getattr(args, arg_name) or []:
                if item not in target:
                    target.append(item)
        for kv in args.env or []:
            if "=" not in kv:
                raise DboxError(f"--env must be KEY=VALUE, got '{kv}'.")
            k, v = kv.split("=", 1)
            self.env[k] = v
        for k in getattr(args, "unset_env", None) or []:
            self.env.pop(k, None)


@dataclass
class BindingEntry:
    alias: str
    envs: list[str]
    command: list[str]
    last_env: str = ""

    ALIAS_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")

    @classmethod
    def validate_alias(cls, alias: str) -> None:
        if not cls.ALIAS_RE.match(alias) or alias == "dbox":
            raise DboxError(f"Invalid command binding name '{alias}'.")

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"envs": list(self.envs), "command": list(self.command)}
        if self.last_env:
            data["last_env"] = self.last_env
        return data

    @classmethod
    def from_dict(cls, alias: str, data: dict[str, Any]) -> BindingEntry:
        return cls(
            alias,
            list(data.get("envs", [])),
            list(data.get("command", [alias])),
            str(data.get("last_env", "")),
        )
