#!/usr/bin/env bash
set -euo pipefail

REPO_URL="${DBOX_REPO:-https://github.com/hyunel/dbox.git}"
BRANCH="${DBOX_BRANCH:-main}"
INSTALL_DIR="${DBOX_INSTALL_DIR:-$HOME/.local/share/dbox}"
BIN_LINK="$HOME/.local/bin/dbox"

info()  { printf '\033[1;36m[dbox]\033[0m %s\n' "$*"; }
error() { printf '\033[1;31m[dbox] error:\033[0m %s\n' "$*" >&2; exit 1; }

ACTION="install"
SKIP_INIT=0
REBUILD=0
PURGE=0
BUILD_ARGS=()

while [ $# -gt 0 ]; do
    case "$1" in
        install|update|uninstall) ACTION="$1" ;;
        --skip-init) SKIP_INIT=1 ;;
        --rebuild) REBUILD=1 ;;
        --purge) PURGE=1 ;;
        --build-arg) BUILD_ARGS+=("--build-arg" "${2:?--build-arg requires KEY=VALUE}"); shift ;;
        -h|--help)
            echo "Usage: install.sh [install|update|uninstall] [--skip-init] [--rebuild] [--purge] [--build-arg KEY=VAL]"
            exit 0
            ;;
        *) error "Unknown argument: $1" ;;
    esac
    shift
done

resolve_dir() {
    if [ -L "$BIN_LINK" ]; then
        dirname "$(readlink -f "$BIN_LINK")"
    else
        echo "$INSTALL_DIR"
    fi
}

sync_venv() {
    local dir="$1"
    python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' \
        || error "Python 3.10+ is required."
    [ -x "$dir/.venv/bin/python" ] || python3 -m venv "$dir/.venv"
    "$dir/.venv/bin/pip" install -q --upgrade "rich>=13.9.0"
}

clean_rc() {
    local rc="$1"
    [ -f "$rc" ] && grep -q 'shell-init\.sh' "$rc" || return 0
    local tmp; tmp="$(mktemp)"
    awk '/^# dbox/{s=1;next} s&&/shell-init\.sh/{s=0;next} {s=0} !/shell-init\.sh/' "$rc" > "$tmp"
    mv "$tmp" "$rc"
}

do_install() {
    command -v docker >/dev/null || command -v podman >/dev/null || error "Docker or Podman is required."
    if [ -d "$INSTALL_DIR/.git" ]; then
        git -C "$INSTALL_DIR" pull --ff-only origin "$BRANCH"
    else
        mkdir -p "$(dirname "$INSTALL_DIR")"
        git clone --depth 1 --branch "$BRANCH" "$REPO_URL" "$INSTALL_DIR"
    fi
    sync_venv "$INSTALL_DIR"
    mkdir -p "$(dirname "$BIN_LINK")"
    ln -sfn "$INSTALL_DIR/dbox" "$BIN_LINK"
    "$BIN_LINK" install-shell
    [ "$SKIP_INIT" -eq 0 ] && "$BIN_LINK" init "${BUILD_ARGS[@]}"
    info "Installed! Reload your shell, then run: dbox --help"
}

do_update() {
    local dir; dir="$(resolve_dir)"
    [ -d "$dir/.git" ] || error "dbox is not installed at $dir."
    local old_rev new_rev
    old_rev="$(git -C "$dir" rev-parse HEAD)"
    git -C "$dir" pull --ff-only
    new_rev="$(git -C "$dir" rev-parse HEAD)"
    sync_venv "$dir"
    "$BIN_LINK" install-shell
    if [ "$SKIP_INIT" -eq 0 ] && { [ "$REBUILD" -eq 1 ] || git -C "$dir" diff --name-only "$old_rev" "$new_rev" | grep -qE '^(Dockerfile|entrypoint-.*\.sh|dbox-open\.sh)$'; }; then
        "$BIN_LINK" init "${BUILD_ARGS[@]}"
    fi
    info "Updated ($old_rev -> $new_rev)."
}

do_uninstall() {
    [ -x "$BIN_LINK" ] && "$BIN_LINK" stop --all 2>/dev/null || true
    local dir; dir="$(resolve_dir)"
    rm -f "$BIN_LINK"
    for rc in "$HOME/.bashrc" "$HOME/.zshrc" "$HOME/.profile"; do clean_rc "$rc"; done
    [ "$dir" = "$INSTALL_DIR" ] && rm -rf "$INSTALL_DIR"
    if [ "$PURGE" -eq 1 ]; then
        rm -rf "${DBOX_HOME:-$HOME/.dbox}"
        local engine; engine="$(command -v docker || command -v podman || true)"
        [ -n "$engine" ] && "$engine" images --format '{{.Repository}}:{{.Tag}}' | grep -E '^dbox-(base|env-|comp-)' | xargs -r "$engine" rmi -f >/dev/null 2>&1 || true
    fi
    info "Uninstalled."
}

"do_$ACTION"
