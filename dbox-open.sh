#!/bin/bash
set -euo pipefail

if [ -x /opt/components/browser/open ] && { [ -n "${DISPLAY:-}" ] || [ -n "${WAYLAND_DISPLAY:-}" ]; }; then
    exec /opt/components/browser/open "$@"
fi

printf '\033[36m[dbox]\033[0m URL intercepted: %s\n' "$*" >&2
