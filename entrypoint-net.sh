#!/bin/bash
set -euo pipefail

rm -f /.dockerenv

# Fallback to veth when dummy kernel module is unavailable
if [ -n "${DBOX_MAC:-}" ]; then
    if ! ip link show eth0 >/dev/null 2>&1; then
        ip link add eth0 type dummy 2>/dev/null \
            || ip link add eth0 type veth peer name eth0p 2>/dev/null \
            || true
    fi
    ip link set dev eth0 address "${DBOX_MAC}" 2>/dev/null || true
    ip link set dev eth0 up 2>/dev/null || true
fi

if [ "${DBOX_PROXY_MODE:-none}" = "none" ]; then
    exec sleep infinity
fi

SOCAT_PID=""
SOCKS_ADDR="127.0.0.1"
SOCKS_PORT="10808"

IFACE="${DBOX_IFACE:-enp0s3}"

if [ "${DBOX_PROXY_TRANSPORT:-unix}" = "unix" ]; then
    SOCK_PATH="/run/dbox/proxy.sock"
    for _ in $(seq 1 50); do
        [ -S "$SOCK_PATH" ] && break
        sleep 0.1
    done
    if [ ! -S "$SOCK_PATH" ]; then
        echo "[dbox-net] ERROR: Proxy socket $SOCK_PATH not found." >&2
        exit 1
    fi
    socat TCP-LISTEN:10808,bind=127.0.0.1,reuseaddr,fork "UNIX-CONNECT:${SOCK_PATH}" &
    SOCAT_PID=$!
else
    # macOS / VM Docker mode: connect to host gateway and drop all non-proxy direct egress
    SOCKS_ADDR="$(getent ahostsv4 "${DBOX_PROXY_HOST}" | awk 'NR==1{print $1}')"
    SOCKS_PORT="${DBOX_PROXY_PORT}"
    if [ -z "${SOCKS_ADDR}" ]; then
        echo "[dbox-net] ERROR: Could not resolve proxy host '${DBOX_PROXY_HOST}'." >&2
        exit 1
    fi
    iptables -P OUTPUT DROP
    iptables -A OUTPUT -o lo -j ACCEPT
    iptables -A OUTPUT -o "${IFACE}" -j ACCEPT
    iptables -A OUTPUT -d "${SOCKS_ADDR}" -p tcp --dport "${SOCKS_PORT}" -j ACCEPT
    iptables -A OUTPUT -d "${SOCKS_ADDR}" -p udp --dport "${SOCKS_PORT}" -j ACCEPT
fi

cat > /tmp/hev.yml <<EOF
tunnel:
  name: ${IFACE}
  mtu: ${DBOX_MTU:-1500}
  ipv4: 192.168.1.100

socks5:
  port: ${SOCKS_PORT}
  address: ${SOCKS_ADDR}
  udp: '${DBOX_SOCKS_UDP:-udp}'
EOF

if [ -n "${DBOX_PROXY_USER:-}" ]; then
    cat >> /tmp/hev.yml <<EOF
  username: '${DBOX_PROXY_USER}'
  password: '${DBOX_PROXY_PASS:-}'
EOF
fi

cat >> /tmp/hev.yml <<EOF

mapdns:
  address: 192.168.1.1
  port: 53
  network: 198.18.0.0
  netmask: 255.254.0.0
  cache-size: 10000

misc:
  log-level: warn
EOF

/usr/local/bin/hev-socks5-tunnel /tmp/hev.yml &
HEV_PID=$!

for _ in $(seq 1 50); do
    if ip link show "${IFACE}" >/dev/null 2>&1; then
        ip link set dev "${IFACE}" up
        if [ "${DBOX_PROXY_TRANSPORT:-unix}" != "unix" ]; then
            GW="$(ip route show default | awk 'NR==1{print $3}')"
            DEV="$(ip route show default | awk 'NR==1{print $5}')"
            [ -n "${GW}" ] && [ -n "${DEV}" ] && ip route replace "${SOCKS_ADDR}/32" via "${GW}" dev "${DEV}" 2>/dev/null || true
        fi
        ip route replace default dev "${IFACE}"
        break
    fi
    sleep 0.1
done

if ! ip route show | grep -q "^default dev ${IFACE}"; then
    echo "[dbox-net] ERROR: Failed to bring up ${IFACE} default route." >&2
    exit 1
fi

touch /run/dbox/net.ready

cleanup() {
    rm -f /run/dbox/net.ready
    kill "$HEV_PID" ${SOCAT_PID:+"$SOCAT_PID"} 2>/dev/null || true
    exit 0
}
trap cleanup TERM INT

if [ -n "${SOCAT_PID}" ]; then
    wait -n "$HEV_PID" "$SOCAT_PID"
else
    wait "$HEV_PID"
fi
cleanup
