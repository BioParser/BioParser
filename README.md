# BioParser

**Pitch:** https://bioparser.github.io/BioParser/

[![CI](https://github.com/BioParser/BioParser/actions/workflows/ci.yml/badge.svg)](https://github.com/BioParser/BioParser/actions/workflows/ci.yml)

BioParser extracts mammal trait data (for example body length and weight) from born-digital scientific PDFs. Everything runs locally: MinerU splits the article into traceable blocks, and a local LLM served by vLLM extracts observations with evidence.

> **Status: early development.** `POST /api/extractions` stores a PDF and creates a job. The parser and extractor workers advance it. When the job is `done`, `GET /api/jobs/{job_id}/ets` returns the ETS rows, and the web UI shows them at `/ui/jobs/{job_id}` with CSV and JSON downloads. Details: [docs/api.md](docs/api.md).

## Quick start (Docker Compose)

**NOTE:** Make sure to have at least 50GB of available storage space before running BioParser.

Runs the full stack: API, the parser worker, the extractor worker, MinerU, vLLM, Redis, and central logs with uptime and job dashboards (Loki, Alloy, Grafana).

Prerequisites: Docker with Compose v2. The default stack uses an NVIDIA GPU and needs the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html). A CPU stack is also available.

1. Create your config (`.env` is gitignored):

```sh
   cp .env.example .env
```

   Make the secret files (the passwords, the API key and the Grafana password) in
   `secrets/`, which Git ignores. Compose does not start without them. A stack that had
   its passwords in `.env` needs one more step: see [Secrets](docs/docker-compose.md#secrets).

```sh
   python3 scripts/generate_secrets.py
```

   Write a Hugging Face **read** token with access to the private default model
   `bioparser/bioparser-qwen3.5-4b-b4v6` into `secrets/hf_token` (or set `VLLM_MODEL=Qwen/Qwen3.5-4B`
   in `.env` for public smoke testing without access).

   The `COMPOSE_FILE` line in `.env` selects the GPU stack. For CPU, change it to:

```sh
   COMPOSE_FILE=docker-compose.yml:docker-compose.cpu.yml:docker-compose.logging.yml
```

2. Build and start:

```sh
   docker compose up --build
```

   `bash bioparser-compose up` starts this same stack plus a hot-reload overlay. It does not change `.env`. Port 8080 still serves the UI built into the API image, and that copy does not pick up frontend edits. Open `http://localhost:5173/ui/` for UI work. Details: [docs/docker-compose.md](docs/docker-compose.md#dev-overlay).

   The first run is slow: the MinerU service downloads its models during its image build, and vLLM downloads the model set in `VLLM_MODEL` (default `bioparser/bioparser-qwen3.5-4b-b4v6`). The extractor image does not download a model; it calls the vLLM service. The API starts after `redis` and `postgres` are healthy and `migrate` has created the `bioparser_app` login and the `jobs` table. `migrate` waits for `postgres`. The parser worker starts after `mineru` and Redis do. The extractor worker starts after `vllm` and Redis do. The API and both workers log in as `bioparser_app` with `secrets/postgres_app_password`. `migrate` logs in as the `bioparser` superuser with `secrets/postgres_password` and sets the `bioparser_app` password. An existing `postgres-data` volume picks up `bioparser_app` on the next start. Removing that volume recreates the cluster.

3. Check the API:

```sh
   curl localhost:8080/health
   # {"status":"ok"}
```

4. Submit a sample paper. This stores the document and queues a job. The workers parse and extract it. Poll the job id from the response:

```sh
   curl -H "X-API-Key: $(cat secrets/bioparser_api_key)" \
     -F file=@tests/parser/fixtures/plos-biology-3000248.pdf localhost:8080/api/extractions
```

Stop with `Ctrl+C` or `docker compose down`.

| Service | Address on the host |
|---|---|
| API | `http://localhost:8080` (Swagger UI: `/docs`) |
| Web UI | `http://localhost:8080/ui/` |
| vLLM (OpenAI-compatible) | `http://localhost:8000/v1` |
| Grafana (logs, uptime and jobs of all services) | `http://localhost:3000` (user `admin`) |
| MinerU, Redis, Postgres, Loki, Alloy, docker-api, container-status | not published (internal network only) |

Published ports bind to `127.0.0.1` only. Ports, environment variables, log queries, and `scripts/test_prompt.py`: [docs/docker-compose.md](docs/docker-compose.md).

## Default extraction path

`POST /api/extractions` uses the `default` extraction path (`extractor="default"`, artifact version `6`, stored at `<parse_ref>/extracted/default/6/<job_id>`). It runs the fine-tuned `bioparser/bioparser-qwen3.5-4b-b4v6` model served by vLLM and outputs grounded observations targeting the 20 ETS columns defined in [docs/annotation.md](docs/annotation.md):

- **Document blocking & gating:** Renders MinerU text and HTML tables into cleaned document blocks (36,000-character budget with `<context>` headers for multi-part papers) and skips non-measurement blocks using a 1-token `P("no")` abstention gate (`BIOPARSER_EXTRACT_DECISION_THRESHOLD=0.50`).
- **GPU vs CPU mode:** The GPU Compose stack (`docker-compose.gpu.yml`) runs 8 sampled passes with 5-vote value and context consensus (`BIOPARSER_EXTRACT_SAMPLES=8`, `BIOPARSER_EXTRACT_MIN_VOTES=5`, `temperature=1.0`, `min_p=0.2`). The CPU Compose stack (`docker-compose.cpu.yml`) and OKD CPU ConfigMap default to `BIOPARSER_EXTRACT_SAMPLES=0` (single-pass greedy fast path).
- **Deterministic grounding:** Links each extracted record back to exact table cells (`row`, `column`) or text spans in the `ParserArtifact`, resolves abbreviated taxa and table headers, discards ungrounded values, and maps verified observations to ETS v0.10 rows via the [ETS adapter](docs/ets-adapter.md).

## Running on an OKD cluster (Kubernetes)

Manifests live under [manifests/](manifests/). Run `./manifests/okd-apply.sh validate`, then `diff` and `apply` ([manifests/README.md](manifests/README.md)). vLLM on OKD CPU uses the logprob patch in [manifests/vllm/](manifests/vllm/).

## Local development (uv)

Prerequisites: [uv](https://docs.astral.sh/uv/). The project pins Python 3.13; `uv sync` downloads it if missing.

```sh
uv sync
```

### Run the API

```sh
uv run bioparser
```

Serves on `http://127.0.0.1:8080`. The parser worker calls the Compose `mineru` service. The extractor worker calls vLLM.

> The host API reads `.env` if it exists. `BIOPARSER_REDIS_URL` and `BIOPARSER_DATABASE_URL` are required, and an empty value is rejected. `.env.example` sets Redis to `redis://redis:6379/0`, which only resolves inside Compose. A host run needs both URLs pointed at services the host can reach. Compose sets the API's database URL to the `bioparser_app` login. A host run of the API or a worker uses that login: put its password in `BIOPARSER_DATABASE_URL`, or in `BIOPARSER_DATABASE_PASSWORD` in the shell (`BIOPARSER_REDIS_PASSWORD` for Redis). `bioparser-migrate` connects as `bioparser`, upgrades, and then sets `POSTGRES_APP_PASSWORD` on `bioparser_app`.
> The API does not start without `BIOPARSER_API_KEY` (in Compose, `secrets/bioparser_api_key`). For local development only, set `BIOPARSER_AUTH_DISABLED=true` instead.

### Run the UI

Prerequisites: [Node.js](https://nodejs.org/), the version in `.nvmrc`. With [fnm](https://github.com/Schniz/fnm) or nvm, run `fnm use` (or `nvm use`) to switch to it.

```sh
cd frontend
npm ci
npm run dev
```

Open `http://localhost:5173/ui/`. The page reloads when you save a file. The dev server forwards `/api` and `/ready` to the API on `127.0.0.1:8080` (`BIOPARSER_DEV_API_ORIGIN` overrides that), so run `uv run bioparser` in a second terminal. Against the Compose stack, `bash bioparser-compose up` sets the override to `http://bioparser:8080` and serves this dev server on port 5173. Port 8080 still serves the UI built into the API image.

> The UI asks for the API key (in Compose, the content of `secrets/bioparser_api_key`) when it first opens and sends it with every request. "Remember on this device" keeps the key after the tab is closed; the **API key** page forgets it. With `BIOPARSER_AUTH_DISABLED=true` the API accepts any key, so run it with a real key to check the key screen.

To review the UI without the backend, run `npm run dev:mock` instead of `npm run dev`, then open `http://127.0.0.1:5173/ui/`. There is no generate step. The dashboard lists about sixteen fixture jobs whose names are lowercase and name the state they mock (queued, parsing, waiting, failed, done, …). Done jobs are the oldest. The showcase job with the table-cell walk is `22222222-2222-4222-8222-222222222222` (`done, table cells, showcase.pdf`). The other done jobs use different row sets; `12121212-1212-4212-8212-121212121212` (`done, full results.pdf`) serves the combined extraction for manual browsing. The mock sets a session API key so the key screen does not block the page. The browser layout tests use the same mock. Replacing `frontend/mock/fixtures/plos-biology-1002000.mineru.json` is a maintainer step when MinerU's output changes; it is not part of running the UI.

The dashboard lists jobs in pages of ten, with status and parser filters in the URL. It refreshes unfinished jobs every five seconds and pauses polling in hidden tabs. The services panel checks `/ready` on the same interval.

To show a Grafana link, set `VITE_GRAFANA_URL` in `frontend/.env.local` before building (see `frontend/.env.example`). For the API image, pass `--build-arg VITE_GRAFANA_URL=http://localhost:3000` to `docker build`. This is a build-time setting; without it, the link is hidden.

After a change to the API, regenerate the UI's API types and commit both files. CI fails while they are out of date.

```sh
cd frontend
npm run gen:api
```

The API image builds the UI, and the API serves it at `/ui`. To serve a local build without Compose:

```sh
(cd frontend && npm run build)
BIOPARSER_UI_DIST_PATH=frontend/dist uv run bioparser
```

### Parse a PDF

```sh
uv run python scripts/pdfparse.py tests/parser/fixtures/plos-biology-3000248.pdf -o artifact.json
```

<<<<<<< HEAD
Omit `-o` to print the artifact JSON to stdout. Parsing uses the MinerU backend (a running MinerU service or Compose stack). For the PDF viewer (`pdf-view`), CLI options, or building the worker image, see [docs/parser.md](docs/parser.md).
=======
Omit `-o` to print the artifact JSON to stdout. This uses the default backend. For the PDF viewer (`scripts/pdf_view.py`), the MinerU backend, or building the worker image, see [docs/parser.md](docs/parser.md).
>>>>>>> 30ee338d (Move developer scripts out of the bioparser package)

### Send a prompt to vLLM

With the Compose stack running:

```sh
uv run python scripts/test_prompt.py "Say hello in one sentence"
```

This calls vLLM directly, not the API. Options: `uv run python scripts/test_prompt.py --help`.

## Checks and tests

Same commands as CI:

```sh
uv run ruff check .
uv run ruff format --check .
uv run mypy .
uv run pytest -m "not integration and not network and not compose"
uv run pytest -m network
uv run pytest -m compose  # the secrets in the Compose config, needs the Docker CLI
BIOPARSER_TEST_COMPOSE_STACK=1 uv run pytest tests/test_compose_stack.py  # starts containers
```

Auto-fix: `uv run ruff check --fix` and `uv run ruff format`.

For the UI, in `frontend/` (the same checks as CI's Frontend job):

```sh
npm run lint
npm run typecheck
npm run test
npm run build
```

Auto-fix lint and formatting: `npx biome check --write .`

Integration tests need Redis at `BIOPARSER_TEST_REDIS_URL` (default `redis://localhost:6379/15`); without it they are skipped:

```sh
uv run pytest -m integration
```

Install the pre-commit hooks (uv lock, ruff, mypy) once:

```sh
uv run pre-commit install
```

Run them on all files: `uv run pre-commit run --all-files`.

## Documentation

- [Annotation guide](docs/annotation.md): 20 ETS columns, annotation rules, and default extraction path
- [Architecture](docs/architecture.md): target design, components, data contracts
- [Extraction artifact](docs/extraction-artifact.md): grounded observation schema and table-cell citations
- [ETS adapter](docs/ets-adapter.md): mapping grounded observations to ETS v0.10 rows
- [API](docs/api.md): HTTP contract, current scope, module layout
- [Docker Compose](docs/docker-compose.md): services, environment variables, logs, host scripts
- [Local PDF parser](docs/parser.md): parser backends and the dev viewer
- [Collaboration practices](docs/collaboration.md): branching, PRs, reviews
- [Definition of Done](docs/dod.md)
- [Further development](docs/further-development.md): handover summary, known limitations, and recommended next steps
