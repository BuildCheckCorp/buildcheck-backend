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
    PATH=/opt/venv/bin:$PATH \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

WORKDIR /srv

COPY pyproject.toml uv.lock .python-version ./

# INSTALL_DEV=1 adds pytest & co. (used by docker-compose.test.yml).
ARG INSTALL_DEV=0
RUN --mount=type=cache,target=/root/.cache/uv \
    if [ "$INSTALL_DEV" = "1" ]; then uv sync --locked; else uv sync --locked --no-dev; fi

# Chromium for parsers that need JS rendering. INSTALL_BROWSER=0 gives a slim
# image; parsers then fall back to plain HTTP and log an error for JS pages.
ARG INSTALL_BROWSER=1
RUN if [ "$INSTALL_BROWSER" = "1" ]; then \
        apt-get update && apt-get install -y --no-install-recommends libatomic1 \
        && playwright install --with-deps chromium \
        && rm -rf /var/lib/apt/lists/*; \
    fi

COPY . .
RUN sed -i 's/\r$//' docker-entrypoint.sh && chmod +x docker-entrypoint.sh \
    && useradd --create-home --uid 10001 app \
    && mkdir -p /ms-playwright && chown -R app:app /srv /ms-playwright
USER app

EXPOSE 8000
ENTRYPOINT ["./docker-entrypoint.sh"]
CMD ["api"]
