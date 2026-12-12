<div align="center">

# dbox

**Lightweight isolated environments with forced proxying, custom fingerprints, and multi-env command routing.**

![Linux & macOS](https://img.shields.io/badge/platform-Linux%20%7C%20macOS-0d1117?style=flat-square)
![Docker & Podman](https://img.shields.io/badge/runtime-Docker%20%7C%20Podman-2496ed?style=flat-square&logo=docker&logoColor=white)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776ab?style=flat-square&logo=python&logoColor=white)

<br/>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/docs/demo-picker-dark.png" />
  <source media="(prefers-color-scheme: light)" srcset=".github/docs/demo-picker-light.png" />
  <img src=".github/docs/demo-picker-light.png" alt="dbox interactive multi-environment picker" width="840" />
</picture>

</div>

---

## Features

- **Forced proxy egress** — Routes all TCP/UDP/DNS through each env's proxy.
- **Isolated identity** — Per-env `$HOME`, timezone, locale, hostname, and MAC.
- **Multi-env router** — Bind commands to one env or pick interactively.
- **Reusable presets** — Share host toolchains, configs, and package caches across envs.
- **Mirror workspaces** — Concurrent commands mount `$PWD` without host username.

---

## Quickstart

**Requirements:** `uv` (Python 3.10+) and **Docker** or **Podman** (Linux / macOS).

```bash
# 1. Install dependencies, CLI & shell integration (bash / zsh)
uv sync
ln -sfn "$(pwd)/dbox" ~/.local/bin/dbox
dbox install-shell
source ~/.bashrc   # or: source ~/.zshrc

# 2. Build base image once
dbox init

# 3. Create isolated environments
dbox create us \
  --tz America/Los_Angeles \
  --lang en_US.UTF-8 \
  --proxy socks5://127.0.0.1:7890 \
  --hostname macbook-us \
  --user alex \
  --preset node --preset uv

dbox create jp \
  --tz Asia/Tokyo \
  --lang ja_JP.UTF-8 \
  --proxy socks5://127.0.0.1:7891 \
  --preset node --preset uv

# 4. Bind any command & run
dbox bind curl us
dbox bind curl jp

cd ~/workspace
curl -s https://ipinfo.io/timezone               # interactive picker
DBOX_ENV=us curl -s https://ipinfo.io/timezone   # direct override
```

> [!TIP]
> Need extra system packages in an environment? Run `dbox customize <env>` to install and save them to that environment.

---

## Architecture

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset=".github/docs/architecture-dark.png" />
    <source media="(prefers-color-scheme: light)" srcset=".github/docs/architecture-light.png" />
    <img src=".github/docs/architecture-light.png" alt="dbox architecture" width="880" />
  </picture>
</p>

> [!NOTE]
> Set `DBOX_RUNTIME=podman` or `DBOX_RUNTIME=docker` to choose a container engine explicitly (auto-detected by default).

---

## Commands

| Command | Description |
| :--- | :--- |
| `dbox init [--base-image IMG]` | Build base image |
| `dbox create <env> [flags]` | Create an isolated environment |
| `dbox set <env> [flags]` | Update environment config |
| `dbox ls` / `dbox show <env>` | List or inspect environments |
| `dbox run <env> -- <cmd...>` | Run a command in `<env>` |
| `dbox shell <env>` | Open a shell in `<env>` |
| `dbox customize <env>` | Install packages into `<env>` |
| `dbox bind <cmd> <env> [-- <real>]` | Bind a command to one or more envs |
| `dbox unbind <cmd> [env]` | Remove a command binding |
| `dbox presets` | List available mount & toolchain presets |
| `dbox component <ls\|install\|rm> [name]` | Manage optional components (see [fingerprint-chromium](components/fingerprint-chromium/README.md)) |
| `dbox stop <env \| --all>` / `dbox rm <env>` | Stop or delete environment(s) |

<details>
<summary><b>Environment Flags & Custom Presets</b></summary>

**Flags:**
- Network: `--proxy <url|none>`, `--socks-udp udp|tcp`, `--dns <ip|auto>`
- Locale: `--tz <zone>`, `--lang <locale>`, `--language <langs>`
- Fingerprints: `--hostname`, `--user`, `--machine-id`, `--mac`, `--cpus`, `--memory`, `--shm-size`
- Mounts & Presets: `--preset <name|*>`, `--tool <cmd|path>`, `--mount <host:container[:ro]>`, `--env KEY=VAL`, `--gui [on|off]`, `--gpu [all|0|none]`, `--mount-cwd [on|off]`

**Custom presets (`~/.dbox/presets/personal.json`):**

Supports `bins`, `dirs`, `files` (with optional `"mode": "rw"` and `~/` target expansion to container `$HOME`), `caches`, and `env`:

```json
{
  "description": "Shared SSH & Git config",
  "files": [
    { "host": "~/.ssh/config", "target": "~/.ssh/config" },
    { "host": "~/.ssh/known_hosts", "target": "~/.ssh/known_hosts", "mode": "rw" },
    { "host": "~/.ssh/id_ed25519", "target": "~/.ssh/id_ed25519" },
    { "host": "~/.gitconfig", "target": "~/.gitconfig" }
  ],
  "dirs": [
    { "host": "~/.config/git", "target": "~/.config/git" }
  ]
}
```

</details>
