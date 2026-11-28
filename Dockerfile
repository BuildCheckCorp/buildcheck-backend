# One image, two entrypoints: `api` (default) and `parser-worker`.
FROM python:3.12-slim AS base

# Dependencies are installed by uv from the lock file (uv.lock), so every build
# gets exactly the same versions.
COPY --from=ghcr.io/astral-sh/uv:0.11.23 /uv /bin/uv

# The virtual environment lives outside /srv: docker-compose.test.yml mounts the
# source tree over /srv and must not hide it.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH=/opt/venv/bin:$PATH

# Playwright's node driver (it talks CDP to Obscura) needs libatomic.
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv

COPY pyproject.toml uv.lock .python-version ./

# INSTALL_DEV=1 adds pytest & co. (used by docker-compose.test.yml).
ARG INSTALL_DEV=0
RUN --mount=type=cache,target=/root/.cache/uv \
    if [ "$INSTALL_DEV" = "1" ]; then uv sync --locked; else uv sync --locked --no-dev; fi

# Obscura (github.com/h4ckf0r0day/obscura, stealth build): the browser of the parsers
# that need JS rendering, started for each run (parsers/obscura.py). INSTALL_OBSCURA=0
# gives a slim image (tests); browser pages then fail with a journaled error.
ARG INSTALL_OBSCURA=1
ARG OBSCURA_VERSION=0.2.7
ARG OBSCURA_SHA256_AMD64=1d6514beacef9fe75671f4bf7a66d3a7bceef9bde39f8156d1ca4a701eb1e216
ARG OBSCURA_SHA256_ARM64=f51167d7ae98be6c6327d3e7e015e74430e190ea6846589e3c131e10641a52b7
ARG TARGETARCH
RUN if [ "$INSTALL_OBSCURA" = "1" ]; then \
        case "${TARGETARCH:-amd64}" in \
            amd64) arch=x86_64; sha="$OBSCURA_SHA256_AMD64" ;; \
            arm64) arch=aarch64; sha="$OBSCURA_SHA256_ARM64" ;; \
            *) echo "no Obscura build for $TARGETARCH" >&2; exit 1 ;; \
        esac \
        && python -c "import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], '/tmp/obscura.tgz')" \
            "https://github.com/h4ckf0r0day/obscura/releases/download/v${OBSCURA_VERSION}/obscura-${arch}-linux-stealth.tar.gz" \
        && echo "$sha  /tmp/obscura.tgz" | sha256sum -c - \
        && mkdir -p /opt/obscura && tar xzf /tmp/obscura.tgz -C /opt/obscura && rm /tmp/obscura.tgz \
        && ln -s /opt/obscura/obscura /usr/local/bin/obscura \
        && obscura --version; \
    fi

COPY . .
RUN sed -i 's/\r$//' docker-entrypoint.sh && chmod +x docker-entrypoint.sh \
    && useradd --create-home --uid 10001 app \
    && mkdir -p /data/snapshots \
    && chown -R app:app /srv /data
USER app

EXPOSE 8000
ENTRYPOINT ["./docker-entrypoint.sh"]
CMD ["api"]
