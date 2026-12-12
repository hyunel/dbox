#!/bin/bash
set -euo pipefail

CHROME_BIN="/opt/components/browser/bin/chrome"
[ -x "${CHROME_BIN}" ] || { echo "[dbox] Browser binary not found: ${CHROME_BIN}" >&2; exit 1; }

FOREGROUND=0
if [ "${1:-}" = "--fg" ]; then
    FOREGROUND=1
    shift
fi

# Prefer explicit FINGERPRINT env var; fall back to deterministic seed from /etc/machine-id
SEED="${FINGERPRINT:-$(python3 -c 'import hashlib; print(int(hashlib.sha256(open("/etc/machine-id").read().strip().encode()).hexdigest()[:8], 16) & 0x7fffffff)' 2>/dev/null || echo 1000)}"
RAW_LANG="${LANG:-en_US.UTF-8}"
DEFAULT_BCP="${RAW_LANG%%.*}"
DEFAULT_BCP="${DEFAULT_BCP/_/-}"
SHORT_LANG="${DEFAULT_BCP%%-*}"
LANG_CODE="${LANG_CODE:-${DEFAULT_BCP}}"
ACCEPT_LANG="${ACCEPT_LANG:-${LANG_CODE},${SHORT_LANG};q=0.9,en;q=0.8}"

export LIBGL_ALWAYS_SOFTWARE=1
unset GTK_MODULES

ARGS=(
    "--fingerprint=${SEED}"
    "--user-data-dir=${HOME}/.config/fingerprint-chromium"
    "--lang=${LANG_CODE}"
    "--accept-lang=${ACCEPT_LANG}"
    "--disable-non-proxied-udp"
    "--ozone-platform-hint=auto"
    "--use-gl=angle"
    "--use-angle=swiftshader"
    "--password-store=basic"
    "--no-sandbox"
    "--no-first-run"
)
[ -n "${FINGERPRINT_PLATFORM:-}" ] && ARGS+=("--fingerprint-platform=${FINGERPRINT_PLATFORM}")
[ -n "${WM_CLASS:-}" ] && ARGS+=("--class=${WM_CLASS}")
[ -n "${TZ:-}" ] && ARGS+=("--timezone=${TZ}")
if [ -n "${WAYLAND_DISPLAY:-}" ]; then
    ARGS+=("--ozone-platform=wayland" "--enable-wayland-ime" "--wayland-text-input-version=3")
fi

if [ "${FOREGROUND}" = "1" ]; then
    exec "${CHROME_BIN}" "${ARGS[@]}" "$@"
fi
nohup "${CHROME_BIN}" "${ARGS[@]}" "$@" >/dev/null 2>&1 &
