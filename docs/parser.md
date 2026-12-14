# PDF parser

Parse jobs use the MinerU backend (`parser: "mineru"`). The parser worker sends each PDF to a separate MinerU service and maps the result to a [parser artifact](parser-artifact.md): ordered blocks of text and tables with page numbers and bounding boxes. Host tools `scripts/pdfparse.py` and `scripts/pdf_view.py` use the same backend.

## Try it on the host

With a MinerU service running (the Compose stack publishes none, so start one yourself, see [Running MinerU on the host](#running-mineru-on-the-host)):

```sh
uv run python scripts/pdfparse.py tests/parser/fixtures/plos-biology-3000248.pdf -o artifact.json
```

Omit `-o` to print the JSON. To inspect the result visually:

```sh
uv run python scripts/pdf_view.py tests/parser/fixtures/plos-biology-1002000.pdf
```

Then open <http://127.0.0.1:8765/>. Run it with no file to upload a PDF in the browser. The viewer lists the quality tiers the running service offers and caches results per tier.

The scripts reach MinerU at `BIOPARSER_MINERU_BASE_URL` (default `http://127.0.0.1:8001`).

## Scanned PDFs

Scanned PDFs with no text layer work. MinerU reads them with OCR, and the parser artifact has the same shape as for a PDF with text, including boxes for highlighting.

## Quality tiers

MinerU quality is set by `BIOPARSER_MINERU_TIER` on the parser worker.

| Tier | What runs | Used by |
|------|-----------|---------|
| `flash` | Native PDF text only, no models | not used |
| `basic` | Layout, OCR, formula and table models, no vision model | CPU stack (default) |
| `standard` | Basic plus MinerU's vision model. Clean native text and tables are kept. | GPU stack (default) |
| `advanced` | Like standard, but every block, tables included, goes through the vision model | GPU stack, opt in |

A MinerU service serves its configured tier and everything below it. The CPU image serves up to `basic`, the GPU image up to `advanced`. Each tier is stored under its own artifact path, so changing the tier never reuses another tier's results.

In tables, numeric superscripts and subscripts stay as Unicode script digits. Footnote letter marks on table cells are dropped.

## MinerU service

MinerU runs as its own service, built from `docker/mineru.Dockerfile` with two targets: `cpu` and `gpu`.

```sh
docker build -f docker/mineru.Dockerfile --target cpu -t bioparser-mineru:cpu .
docker build -f docker/mineru.Dockerfile --target gpu -t bioparser-mineru:gpu .
```

- **Models are baked in at build time.** The running image never downloads weights.
- **Dependencies are pinned** by the lock files under `docker/mineru/` (regeneration: `docker/mineru/README.md`). A test checks that the pins match the versions the mapper expects.
- **Patches.** The image carries patches for table cell boxes and character positions. `APPLY_PATCHES=0` builds without them. Comparing patched and unpatched output: [scripts/mineru_parity_lib/README.md](../scripts/mineru_parity_lib/README.md).
- **GPU host.** The GPU image needs an NVIDIA driver recent enough for the CUDA build in the image and an Ampere or newer card.
- **Memory.** MinerU and the extraction model share the GPU stack's card. `VLLM_GPU_FRACTION` sets the extraction model's share. Measure with `nvidia-smi` before lowering it on a small card. On CPU, plan for 8 GB of RAM or more for long papers. Long papers use more RAM, so `MINERU_PROCESSING_WINDOW_SIZE` lowers the peak.
- **Concurrency.** `MINERU_API_CONCURRENCY` sets how many parses run at once. Keep the number of parser workers at or below it.
- **Time limits.** The worker cancels a parse that runs too long. `MINERU_API_TASK_TIMEOUT` must stay above the worker's wait, so only an orphaned parse can hit MinerU's own limit. When that happens, the service reports unhealthy on `/v1/health` until restarted: `docker compose restart mineru`.
- **Telemetry.** The image turns off ONNX Runtime usage telemetry (`ORT_DISABLE_TELEMETRY=1`) and MinerU's own telemetry.

Restart `mineru` if it stays unhealthy. Compose restarts it only when the process exits, so a service whose models failed to load keeps answering 503.

### Running MinerU on the host

```sh
docker build -f docker/mineru.Dockerfile --target cpu -t bioparser-mineru:cpu .
docker run --rm -d --name mineru-host -p 127.0.0.1:8001:8000 bioparser-mineru:cpu
```

## How failures are handled

| Situation | Result |
|-----------|--------|
| MinerU names the PDF unreadable (corrupt, encrypted, too large, unsupported), or the PDF is empty or has no usable text | Job fails as `invalid_pdf`, no retry |
| MinerU rejects the request, or returns an oversized or incompatible result | Job fails as `parse_failed`, no retry. The worker logs the cause. |
| Any other parse failure, or MinerU lost the task | Retried until the job's claims run out, then fails as `retries_exhausted` |
| Parse exceeds the time limit | MinerU task is cancelled and the job fails as `timeout` |
| MinerU is still starting | Job is deferred without using a retry. After an hour it fails as `deferral_expired`. |

Requests to MinerU ignore proxy settings and follow no redirects, so the PDF goes straight to the service.

## Symbol font repair

Some publishers' PDFs (typeset with Advent 3B2) embed symbol fonts whose glyph names do not match what is drawn. A glyph named `comma` can be drawn as `<`, and `six` can be `±`. Readers that trust the font's character map then extract the wrong character.

Before parsing, the parser rewrites those mappings using a table of known font and glyph pairs. The rewritten file is only what the parsers read. The artifact checksum is still the hash of the original PDF.

- Only fonts whose name starts with `Adv` are touched.
- A glyph in a known symbol font that has no entry becomes U+FFFD. A missing character is safer than a wrong one.
- The parser artifact lists what happened in `problems`, each a code and a count. The web UI shows a sentence per problem. Public job and ETS responses do not carry them.
- If the repair cannot finish, the original PDF is parsed unchanged.

The table and the list of known fonts are in the code under `bioparser.parser.advent_repair`. A new symbol seen in a paper needs a new row there, with a fixture or a rendered page as evidence.

## Parser worker

The worker image holds BioParser only and talks to MinerU over HTTP.

```sh
docker build -f docker/parser-worker.Dockerfile -t bioparser-parser-worker .
```

Compose runs it with Redis, the MinerU service and the shared artifact volume at `/data`. To run it without Compose, provide Redis, the queue name, the MinerU URL and a writable artifact directory. The `BIOPARSER_` variables are in `.env.example`.

- **Health.** `GET /health` on port 8081 reports liveness only. It answers while a parse runs.
- **Stopping.** SIGTERM stops fetching new jobs, gives an in-flight parse a short grace period to finish, then cancels it (cancelling the MinerU task as well) and requeues the message so shutdown finishes cleanly.
