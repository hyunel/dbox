#!/usr/bin/env bash
set -euo pipefail

DEST="${DBOX_COMPONENT_DIR:?DBOX_COMPONENT_DIR is required}"
SRC="${DBOX_COMPONENT_SRC:?DBOX_COMPONENT_SRC is required}"

rm -rf "${DEST}/bin"
if [ -n "${DBOX_CHROMIUM_SRC:-}" ] && [ -d "${DBOX_CHROMIUM_SRC}" ]; then
    echo "[fingerprint-chromium] Linking local binary dir ${DBOX_CHROMIUM_SRC} ..." >&2
    ln -sfn "$(realpath "${DBOX_CHROMIUM_SRC}")" "${DEST}/bin"
else
    ARCH="$(uname -m)"
    if [ "${ARCH}" != "x86_64" ]; then
        echo "[fingerprint-chromium] Only x86_64 Linux builds are currently published upstream." >&2
        exit 1
    fi
    URL="$(curl -fsSL https://api.github.com/repos/adryfish/fingerprint-chromium/releases/latest \
        | python3 -c 'import json,sys; assets=json.load(sys.stdin)["assets"]; print(next(a["browser_download_url"] for a in assets if a["name"].endswith("x86_64_linux.tar.xz")))')"
    TMP_ARCHIVE="${DEST}/archive.tar.xz"
    echo "[fingerprint-chromium] Downloading ${URL} ..." >&2
    curl -fL "${URL}" -o "${TMP_ARCHIVE}"
    mkdir -p "${DEST}/bin"
    tar -xJf "${TMP_ARCHIVE}" -C "${DEST}/bin" --strip-components=1
    rm -f "${TMP_ARCHIVE}"
fi

cp "${SRC}/open.sh" "${DEST}/open.sh"
chmod +x "${DEST}/open.sh"
echo "[fingerprint-chromium] Ready at ${DEST}/bin" >&2
