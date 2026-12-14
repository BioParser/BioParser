# BioParser

[![CI](https://github.com/BioParser/BioParser/actions/workflows/ci.yml/badge.svg)](https://github.com/BioParser/BioParser/actions/workflows/ci.yml)

BioParser extracts mammal trait data, such as body length and weight, from scientific PDFs, including scanned ones. It runs entirely on your own hardware, with no external AI services. Every extracted value links back to the exact text or table cell it came from.

Project pitch: <https://bioparser.github.io/BioParser/>

## How it works

1. You upload a PDF through the web UI or the HTTP API. This creates a job.
2. A parser worker turns the PDF into structured text blocks and tables with [MinerU](https://github.com/opendatalab/MinerU).
3. An extractor worker asks a local LLM, served by vLLM, for trait observations. Values that cannot be traced to the source text are dropped.
4. When the job is `done`, you read the result as [ETS](https://ecologicaltraitdata.github.io/ETS/) rows in the web UI, as CSV or JSON, or through the API.

## Quick start

You need Docker Compose v2 and about 50 GB of free disk for image builds and model caches. The default GPU stack also needs the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html). A CPU-only overlay is available.

**1. Configure.**

```sh
cp .env.example .env
python3 scripts/generate_secrets.py
```

The default model, `bioparser/bioparser-qwen3.5-4b-b4v6`, may need access approval on Hugging Face. Request access on the model page, then put a read token in `secrets/hf_token`. For a quick trial without access, set `VLLM_MODEL=Qwen/Qwen3.5-4B` in `.env` instead. Other options are in [Models](docs/docker-compose.md#models). Training and evaluation of the fine-tuned models are in the [fine-tuning repository](https://github.com/BioParser/fine-tuning).

To run on CPU, set this in `.env`:

```sh
COMPOSE_FILE=docker-compose.yml:docker-compose.cpu.yml:docker-compose.logging.yml
```

**2. Start.**

```sh
docker compose up --build
```

The first start is slow because it builds the MinerU image and downloads the model.

This is the deployment-style stack. It runs the built images and does not reload on code changes. If you plan to change code, use `bash bioparser-compose up` instead, which is the same stack with hot reload. See [Development](#development).

**3. Check it is up.**

```sh
curl localhost:8080/health
```

**4. Process a PDF.** Open the web UI at <http://localhost:8080/ui/> and upload a file. The UI asks for the API key, which is in `secrets/bioparser_api_key`. Or use the API:

```sh
KEY=$(cat secrets/bioparser_api_key)
curl -H "X-API-Key: $KEY" -F file=@tests/parser/fixtures/plos-biology-3000248.pdf \
  localhost:8080/api/extractions
# {"job_id": "...", "status": "queued"}

curl -H "X-API-Key: $KEY" localhost:8080/api/jobs/<job_id>        # poll until done
curl -H "X-API-Key: $KEY" localhost:8080/api/jobs/<job_id>/ets    # results
```

Stop with `Ctrl+C` or `docker compose down`.

| Service | Address |
|---------|---------|
| API and OpenAPI docs | <http://localhost:8080> and `/docs` |
| Web UI | <http://localhost:8080/ui/> |
| vLLM (OpenAI-compatible) | <http://localhost:8000/v1> |
| Grafana, logs, uptime, and jobs (user `admin`) | <http://localhost:3000> |

Everything else is internal to the Compose network. Published ports bind to `127.0.0.1` only.

## Documentation

| I want to... | Read |
|--------------|------|
| Configure, secrets, HTTPS, hot reload | [docs/docker-compose.md](docs/docker-compose.md) |
| Call the API from my own code | [docs/api.md](docs/api.md) |
| Search and debug logs | [docs/logs-quick-guide.md](docs/logs-quick-guide.md) |
| Deploy to OKD or Kubernetes | [manifests/README.md](manifests/README.md) |
| Understand the design | [docs/architecture.md](docs/architecture.md) |
| Understand the data formats | [docs/parser-artifact.md](docs/parser-artifact.md), [docs/extraction-artifact.md](docs/extraction-artifact.md), [docs/ets-adapter.md](docs/ets-adapter.md), [docs/annotation.md](docs/annotation.md) |
| Work on the PDF parser or the extractor | [docs/parser.md](docs/parser.md), [docs/extractor.md](docs/extractor.md) |
| Train or evaluate the extraction models | [BioParser/fine-tuning](https://github.com/BioParser/fine-tuning) |
| Contribute code | [CONTRIBUTING.md](CONTRIBUTING.md) |
| Cut a release | [docs/releasing.md](docs/releasing.md) |
| See what is still open | [docs/further-development.md](docs/further-development.md) |

The full index is in [docs/README.md](docs/README.md).

## Development

You need Python 3.13 with [uv](https://docs.astral.sh/uv/), and Node.js for the frontend.

```sh
uv sync
bash bioparser-compose up    # the full stack with hot reload for src/ and the UI
```

`bioparser-compose` is a thin wrapper around `docker compose`. It adds the dev overlay for one run, so use it in place of `docker compose` for any command, such as `down`. The hot-reloading UI is at <http://localhost:5173/ui/>. Port 8080 still serves the UI built into the image.

[CONTRIBUTING.md](CONTRIBUTING.md) explains running the API and UI on the host, the checks CI runs, and how we branch and review. Helper scripts for parsing a PDF or prompting the model directly are in [scripts/README.md](scripts/README.md).

## License

See [LICENSE](LICENSE).
