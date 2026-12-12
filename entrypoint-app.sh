#!/bin/bash
set -euo pipefail

rm -f /.dockerenv

_USER="${DBOX_USER:-dev}"
_UID="${DBOX_UID:-1000}"
_GID="${DBOX_GID:-1000}"
_PROXY_MODE="${DBOX_PROXY_MODE:-none}"
_DNS="${DBOX_DNS:-}"
_HOME="/home/${_USER}"

if [ -n "${TZ:-}" ] && [ -f "/usr/share/zoneinfo/${TZ}" ]; then
    ln -snf "/usr/share/zoneinfo/${TZ}" /etc/localtime
    printf '%s\n' "${TZ}" > /etc/timezone
fi

if [ -n "${LANG:-}" ]; then
    if ! locale -a 2>/dev/null | grep -qi "^${LANG/UTF-8/utf8}$"; then
        if grep -qE "^#? *${LANG} " /etc/locale.gen 2>/dev/null; then
            sed -i -E "s/^# *(${LANG} )/\1/" /etc/locale.gen
            locale-gen "${LANG}" >/dev/null 2>&1 || true
        fi
    fi
    printf 'LANG=%s\n' "${LANG}" > /etc/default/locale
fi

if [ -n "${_DNS}" ]; then
    printf 'nameserver %s\n' "${_DNS}" > /etc/resolv.conf
elif [ "${_PROXY_MODE}" != "none" ]; then
    printf 'nameserver 192.168.1.1\n' > /etc/resolv.conf
fi

if ! getent group "${_GID}" >/dev/null 2>&1; then
    groupadd -g "${_GID}" "${_USER}" 2>/dev/null || groupadd -g "${_GID}" "users-local"
fi
if ! getent passwd "${_UID}" >/dev/null 2>&1; then
    useradd -M -u "${_UID}" -g "${_GID}" -d "${_HOME}" -s /bin/bash "${_USER}"
else
    _EXISTING="$(getent passwd "${_UID}" | cut -d: -f1)"
    if [ "${_EXISTING}" != "${_USER}" ]; then
        usermod -l "${_USER}" -d "${_HOME}" "${_EXISTING}" 2>/dev/null || true
    fi
fi

mkdir -p /etc/sudoers.d
printf '%s ALL=(ALL) NOPASSWD:ALL\n' "${_USER}" > "/etc/sudoers.d/local-${_USER}"
chmod 0440 "/etc/sudoers.d/local-${_USER}"

mkdir -p "${_HOME}"
chown "${_UID}:${_GID}" "${_HOME}" 2>/dev/null || true

_TOOL_PATHS=""
if [ -d /opt/tools/bin ]; then
    _TOOL_PATHS="/opt/tools/bin"
fi
if [ -d /opt/tools ]; then
    for d in /opt/tools/*; do
        [ -d "$d" ] || continue
        [ "$d" = "/opt/tools/bin" ] && continue
        if [ -d "$d/bin" ]; then
            _TOOL_PATHS="${_TOOL_PATHS:+${_TOOL_PATHS}:}$d/bin"
        else
            _TOOL_PATHS="${_TOOL_PATHS:+${_TOOL_PATHS}:}$d"
        fi
    done
fi

# Strip internal sandbox markers before spawning user process
unset DBOX_USER DBOX_UID DBOX_GID DBOX_PROXY_MODE DBOX_DNS DBOX_ENV container

export HOME="${_HOME}"
export USER="${_USER}"
export LOGNAME="${_USER}"
export BROWSER="/usr/local/bin/xdg-open"
export PATH="${_HOME}/.local/bin:${_HOME}/.npm-global/bin:${_HOME}/.bun/bin:${_HOME}/.cargo/bin${_TOOL_PATHS:+:${_TOOL_PATHS}}:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

if [ "$#" -eq 0 ]; then
    set -- /bin/bash
fi

exec gosu "${_UID}:${_GID}" "$@"
