# The BioParser API.
#   docker build -f docker/api.Dockerfile -t bioparser-api .

# uv 0.13.10, the same pin as CI. Index digest so amd64 and arm64 both resolve.
FROM ghcr.io/astral-sh/uv:0.13.10@sha256:a3ea1357342c1a4bf9a0c53a3deb1b55379aefa037338d8113d5771efa01774f AS uv

# python 3.13.16-slim-trixie; index digest so amd64 and arm64 both resolve.
FROM python:3.13-slim@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90 AS base

RUN apt-get update \
    && apt-get install -y --no-install-recommends tini \
    && rm -rf /var/lib/apt/lists/*

#-------------------------------------------

FROM base AS build

COPY --from=uv /uv /uvx /bin/

# uv's cache goes to the cache mount, never into an image layer.
ENV UV_CACHE_DIR=/root/.cache/uv \
    UV_PYTHON_DOWNLOADS=0 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /app

# Locked dependencies first, then the project, so a code change reuses the dependency layer.
RUN --mount=type=cache,target=/root/.cache/uv,sharing=locked \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-editable --no-install-project --no-default-groups --group api

COPY pyproject.toml uv.lock README.md ./
COPY src ./src

RUN --mount=type=cache,target=/root/.cache/uv,sharing=locked \
    uv sync --locked --no-editable --no-default-groups --group api

#-------------------------------------------

# Builds the UI into static files. Node stays in this stage; the runtime image has none.
# Same version as .nvmrc. Index digest so amd64 and arm64 both resolve.
# $BUILDPLATFORM: the output is the same on every platform, so it builds natively.
FROM --platform=$BUILDPLATFORM node:26.13.1-slim@sha256:e6bedef217677b276c591795e169840edd9096dbf13f29df8ef8d1856b8820bc AS ui

WORKDIR /ui

# Locked dependencies first, then the source, so a code change reuses the dependency layer.
COPY frontend/package.json frontend/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm,sharing=locked \
    npm ci --no-audit --no-fund

COPY frontend/ ./
# editVocab.test.ts typechecks against the shared vocab fixture at repo tests/fixtures/.
COPY tests/fixtures/ets_edit_vocab.json /tests/fixtures/ets_edit_vocab.json
ARG VITE_GRAFANA_URL
RUN npm run build

#-------------------------------------------

# Dev stage for the Compose overlay. Not the last stage, so the default build
# stays the production image. Compose mounts the source on /src.

FROM base AS api-dev

RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid 10001 --no-create-home \
        --shell /usr/sbin/nologin app \
    && mkdir -p /data \
    && chown app:app /data

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/src \
    BIOPARSER_UI_DIST_PATH=/app/ui

WORKDIR /app

COPY --from=build --chown=app:app /app/.venv /app/.venv

COPY --from=ui /ui/dist /app/ui

USER app:app

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=3)"]

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["uvicorn", "bioparser.api.app:app", "--reload", "--reload-dir", "/src", "--host", "0.0.0.0", "--port", "8080"]

#-------------------------------------------

FROM base AS runtime

RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid 10001 --no-create-home \
        --shell /usr/sbin/nologin app \
    && mkdir -p /data \
    && chown app:app /data

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    BIOPARSER_UI_DIST_PATH=/app/ui

WORKDIR /app

# Non-editable install: the project lives in the venv, so src is not copied.
COPY --from=build --chown=app:app /app/.venv /app/.venv

# The built UI. Owned by root: the app user only reads it.
COPY --from=ui /ui/dist /app/ui

USER app:app

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=3)"]

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["uvicorn", "bioparser.api.app:app", "--host", "0.0.0.0", "--port", "8080"]
