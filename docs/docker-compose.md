# Docker Compose

How to run BioParser with Compose: what the stack is, what you must configure, and optional overlays. Install and first start are in the [README](../README.md).

The default stack is deployment-style: it runs built images and does not reload on code changes. For development, use the [dev overlay](#dev-overlay).

## What runs

The base file (`docker-compose.yml`) is combined with a **CPU** or **GPU** overlay and, by default, logging. `.env.example` shows the usual `COMPOSE_FILE` value.

| Service | Role | Reachable from your machine |
|---------|------|-----------------------------|
| `bioparser` | HTTP API and built-in UI | `http://127.0.0.1:8080` (`BIOPARSER_PORT`) |
| `vllm` | LLM (OpenAI-compatible API) | `http://127.0.0.1:8000` (`VLLM_PORT`) |
| `grafana` | Log dashboards (with logging overlay) | `http://127.0.0.1:3000` (`GRAFANA_PORT`) |
| `parser-worker` | PDF parse queue consumer | internal |
| `extractor-worker` | Extraction queue consumer | internal |
| `mineru` | PDF layout service for the parser | internal ([host scripts](parser.md) use a separate container) |
| `redis` | Job queue | internal |
| `postgres` | Job and document metadata | internal |
| `migrate` | One-shot schema setup | runs once per `up`, then exits |

With `docker-compose.logging.yml`: Alloy ships container logs to Loki; Grafana reads them. Details and example queries: [logs-quick-guide.md](logs-quick-guide.md).

With `docker-compose.traefik.yml`: HTTPS, Basic Auth, and per-IP rate limiting in front of the API. See [HTTPS and Traefik](#https-and-traefik).

**First start** can take a long time (image builds and model downloads). The API becomes useful after `migrate` succeeds and dependencies pass health checks.

```sh
docker compose up --build
curl http://127.0.0.1:8080/health
```

Stop: `Ctrl+C` or `docker compose down`.

For the passwords and API key the stack needs, see [Secrets](#secrets).

## Configuration

Copy `.env.example` to `.env` and adjust stack choice via `COMPOSE_FILE` (GPU vs CPU overlay). Defaults for ports and models are in `.env.example`.

| Variable | Why you might change it |
|----------|-------------------------|
| `COMPOSE_FILE` | CPU-only stack, drop logging, add Traefik |
| `VLLM_MODEL` | Different model, see [Models](#models) |
| `VLLM_PORT`, `BIOPARSER_PORT`, `GRAFANA_PORT` | Port clashes on the host |
| `BIOPARSER_MINERU_TIER` | Parse quality vs cost ([parser.md](parser.md)) |
| `BIOPARSER_EXTRACT_SAMPLES` / `BIOPARSER_EXTRACT_MIN_VOTES` | GPU consensus vs CPU fast path (overlays set defaults if unset) |
| `VLLM_GPU_FRACTION` | Share GPU between MinerU and vLLM on the GPU stack |
| `BIOPARSER_SECRETS_DIR` | Secret files outside `./secrets` |

Passwords and API keys are **not** env vars. They are files under `secrets/` (see below). Worker URLs inside Compose (`BIOPARSER_MINERU_BASE_URL`, `BIOPARSER_VLLM_BASE_URL`) are wired in the compose files; on the host use `http://127.0.0.1:8000/v1` for `scripts/test_prompt.py`.

Model weights cache on the host under `~/.cache/huggingface` unless you override `HF_CACHE_DIR`.

## Models

vLLM serves the model named by `VLLM_MODEL`. Both fine-tuned models are on Hugging Face. Access may need approval, so request it on the model page, then put a read token in `secrets/hf_token`. The model page shows the current access rules.

| Model | Use |
|-------|-----|
| `bioparser/bioparser-qwen3.5-4b-b4v6` | Default. Most accurate. |
| `bioparser/bioparser-qwen3.5-0.8b-b08v7` | Faster, slightly less accurate overall. |
| `Qwen/Qwen3.5-4B` | Base model, not fine-tuned. For trying the stack without access. Expect poor extraction quality. |

Switch by setting `VLLM_MODEL` in `.env` and running `docker compose up -d vllm`. The extractor prompt and output format are written for the fine-tuned models.

## Secrets

Compose expects a `secrets/` directory (gitignored) before `up`:

```sh
python3 scripts/generate_secrets.py
```

The script creates missing files with random values; it does not overwrite existing files. Use printable ASCII without spaces, quotes, or backslashes.

| File | Used for |
|------|----------|
| `redis_password` | Redis and clients |
| `postgres_password` | DB superuser (`migrate`) |
| `postgres_app_password` | API and workers |
| `bioparser_api_key` | `X-API-Key` on API requests |
| `grafana_admin_password` | Grafana `admin` user |
| `hf_token` | vLLM model download (can be empty for public models only, which excludes both fine-tuned models) |

To point elsewhere, set `BIOPARSER_SECRETS_DIR` in `.env` (same path the script uses).

**Rotating a secret:** replace the file, then `docker compose up -d --force-recreate` the services that mount it. Postgres and Grafana keep their password inside their data volume, so change it there too. If you rotate `postgres_password`, update the role password in Postgres before `migrate` can run again.

## Dev overlay

`bash bioparser-compose up` adds `docker-compose.dev.yml` for one command: hot-reload for `src/` (API and workers) and a Vite dev server on **`http://127.0.0.1:5173/ui/`**. Port 8080 still serves the UI baked into the API image.

```sh
bash bioparser-compose up
bash bioparser-compose down   # include dev services when tearing down
```

Do not add `docker-compose.dev.yml` to `COMPOSE_FILE` in `.env`; the wrapper appends it.

## HTTPS and Traefik

Append `docker-compose.traefik.yml` to `COMPOSE_FILE`. Create a users file (repo ships none):

```sh
htpasswd -nbB <name> '<password>' > docker/traefik/users
chmod 644 docker/traefik/users
```

Set `TRAEFIK_USERS_FILE=./docker/traefik/users` in `.env`. Traefik listens on `TRAEFIK_HTTPS_PORT` (default 443; use 8443 on rootless Docker if 443 is unavailable). Plain HTTP to the API on `127.0.0.1:8080` is unchanged.

Through Traefik you need **both** Basic Auth and `X-API-Key` for `/api/*`. Rate limits apply per client IP (see `docker/traefik/bioparser.yml`). Self-signed TLS is used unless you add your own certs in that file.

```sh
curl -k -u '<name>:<password>' -H "X-API-Key: $(cat secrets/bioparser_api_key)" https://127.0.0.1/health
```

## Test prompt (host)

`scripts/test_prompt.py` talks to vLLM directly, not the API:

```sh
uv run python scripts/test_prompt.py "Say hello in one sentence"
```

Wait until `curl http://127.0.0.1:8000/health` succeeds if the model is still loading.