ARG BASE_IMAGE=debian:trixie-slim
FROM ${BASE_IMAGE}

ARG TARGETARCH=amd64
ARG HEV_VERSION=2.21.0
ARG APT_MIRROR=""

ENV DEBIAN_FRONTEND=noninteractive

RUN if [ -n "${APT_MIRROR}" ]; then \
        for f in /etc/apt/sources.list /etc/apt/sources.list.d/*; do \
            [ -f "$f" ] && sed -i -E "s#https?://(deb|security)\.debian\.org#http://${APT_MIRROR}#g; s#https?://(archive|security)\.ubuntu\.com#http://${APT_MIRROR}#g" "$f"; \
        done; \
    fi \
    && apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    git \
    gosu \
    iproute2 \
    iptables \
    iputils-ping \
    jq \
    less \
    locales \
    nano \
    openssh-client \
    procps \
    socat \
    sudo \
    tzdata \
    unzip \
    vim-tiny \
    && rm -rf /var/lib/apt/lists/*

RUN sed -i -E 's/^# *(en_US|en_GB|ja_JP|zh_CN|zh_TW|de_DE|fr_FR|ko_KR|es_ES)\.UTF-8 UTF-8/\1.UTF-8 UTF-8/' /etc/locale.gen \
    && locale-gen

RUN case "${TARGETARCH}" in \
        amd64) HEV_ARCH="x86_64" ;; \
        arm64) HEV_ARCH="arm64" ;; \
        *) echo "Unsupported arch: ${TARGETARCH}" >&2; exit 1 ;; \
    esac \
    && curl -fsSL "https://github.com/heiher/hev-socks5-tunnel/releases/download/${HEV_VERSION}/hev-socks5-tunnel-linux-${HEV_ARCH}" \
       -o /usr/local/bin/hev-socks5-tunnel \
    && chmod +x /usr/local/bin/hev-socks5-tunnel

COPY entrypoint-net.sh /usr/local/bin/dbox-entrypoint-net
COPY entrypoint-app.sh /usr/local/bin/dbox-entrypoint-app
COPY dbox-open.sh /usr/local/bin/xdg-open
RUN chmod +x /usr/local/bin/dbox-entrypoint-net /usr/local/bin/dbox-entrypoint-app /usr/local/bin/xdg-open \
    && ln -sfn /usr/local/bin/xdg-open /usr/local/bin/open \
    && ln -sfn /usr/local/bin/xdg-open /usr/local/bin/browser

ENTRYPOINT ["/usr/local/bin/dbox-entrypoint-app"]
CMD ["/bin/bash"]
