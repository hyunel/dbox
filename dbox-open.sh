#!/bin/bash
set -euo pipefail

if [ -x /opt/components/browser/open ] && { [ -n "${DISPLAY:-}" ] || [ -n "${WAYLAND_DISPLAY:-}" ]; }; then
    if [ "$(basename "$0")" = "browser" ]; then
        exec /opt/components/browser/open --fg "$@"
    fi
    exec /opt/components/browser/open "$@"
fi

printf '\033[36m[dbox]\033[0m URL intercepted: %s\n' "$*" >&2
