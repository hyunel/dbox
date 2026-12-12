#!/bin/bash
set -euo pipefail

CHROME_BIN="/opt/components/browser/bin/chrome"
[ -x "${CHROME_BIN}" ] || { echo "[dbox] Browser binary not found: ${CHROME_BIN}" >&2; exit 1; }

# Derive a stable per-environment 32-bit fingerprint seed from /etc/machine-id
SEED="$(python3 -c 'import hashlib; print(int(hashlib.sha256(open("/etc/machine-id").read().strip().encode()).hexdigest()[:8], 16) & 0x7fffffff)' 2>/dev/null || echo 1000)"
RAW_LANG="${LANG:-en_US.UTF-8}"
BCP_LANG="${RAW_LANG%%.*}"
BCP_LANG="${BCP_LANG/_/-}"
SHORT_LANG="${BCP_LANG%%-*}"
ACCEPT_LANG="${BCP_LANG},${SHORT_LANG};q=0.9,en;q=0.8"

ARGS=(
    "--fingerprint=${SEED}"
    "--user-data-dir=${HOME}/.config/fingerprint-chromium"
    "--lang=${BCP_LANG}"
    "--accept-lang=${ACCEPT_LANG}"
    "--disable-non-proxied-udp"
    "--no-sandbox"
    "--no-first-run"
)
[ -n "${TZ:-}" ] && ARGS+=("--timezone=${TZ}")

nohup "${CHROME_BIN}" "${ARGS[@]}" "$@" >/dev/null 2>&1 &
