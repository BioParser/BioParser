# Further development

This document summarizes the key next steps and longer-term ideas for BioParser based on the repository state at handover (2026-12-14). Sections 1 to 4 cover concrete gaps and open GitHub issues relative to what is currently implemented, while Section 5 collects optional, longer-term explorations suggested by the team.

## Current state

- **Parsing & extraction:** MinerU 4.2.3 (with Advent 3B2 symbol-font repair, table-cell bounding boxes, character edges, script digits kept in tables, and joining of paragraphs split across tables/captions) paired with the `default` extraction pipeline, which calls the fine-tuned `bioparser/bioparser-qwen3.5-4b-b4v6` language model (trained in the [fine-tuning repository](https://github.com/BioParser/fine-tuning)) served via vLLM to extract 20 core ETS columns plus article-derived `traitName`, normalized `traitUnit` (#551), and article-level `bibliographicCitation`, deterministically grounding results back to text spans and table cells.
- **Backend & storage:** FastAPI, PostgreSQL with Alembic migrations and the least-privilege `bioparser_app` database role, Redis/Dramatiq queues, separate `parser-worker` and `extractor-worker` processes, filesystem-backed artifact storage, job cancellation, soft delete, stage durations, and Postgres-persisted per-job curator ETS edits (`job_ets_edits`, `PATCH /api/jobs/{id}/ets/edits`).
- **Web UI:** React + TypeScript application with batch PDF upload, job reuse for already-uploaded PDFs, live status tracking, and a job page built around a job bar, a results table with table edit mode (CSV/JSON export), and an inspector (PDF page, parse, and field-level evidence highlights).
- **Infrastructure & CI:** Docker Compose stacks (GPU support, Traefik HTTPS/Basic Auth/rate limiting with optional ACME/Let's Encrypt TLS overlays, Alloy/Loki/Grafana centralized logging with overview, jobs, and Traefik dashboards plus container status logging), course/development OKD manifests (`manifests/`, with Traefik, ingress/egress NetworkPolicies, and Alloy/Loki/Grafana plus Kubernetes `container-status`), locked MinerU image dependencies, and a full CI/CD pipeline.

---

## 1. Production platform and performance

The current OKD cluster configuration (`manifests/`) is intended strictly for course and development use (running CPU-only vLLM and MinerU's `basic` tier), not post-course production. The client's top priority for further development is running BioParser reliably on a permanent server.

- **Migration to a permanent GPU-backed production platform:** Move from the course-time OKD setup to a permanent (preferably GPU-backed) server leveraging the existing Docker Compose configurations (`docker-compose.gpu.yml`, `docker-compose.traefik.yml`, the ACME/TLS overlays, and `docker-compose.logging.yml`). GPU hosting enables MinerU's `standard` VLM tier and full 8-sample consensus extraction (`BIOPARSER_EXTRACT_SAMPLES=8`, `BIOPARSER_EXTRACT_MAX_CONCURRENCY=4`), and requires tuning VRAM sharing (`VLLM_GPU_FRACTION`, `MINERU_VIRTUAL_VRAM_SIZE`).
- **Model optimization and resource efficiency:** Both MinerU and the language model are computationally heavy. Evaluate quantization (e.g., FP8/AWQ), lighter models, or optimizing the number of consensus passes to reduce latency and memory footprint.
- **Production security, alerting, and user access:**
  - Replace the single shared `X-API-Key` (`src/bioparser/api/auth.py`, `frontend/src/pages/ApiKeyPage.tsx`) with a model where an admin API key can create and manage per-user API keys (e.g., one key per researcher).
  - Add Grafana service-down alert rules with email notifications (#160) on the production server.
- **Queue and dependency resilience under load:**
  - Account for vLLM load/busy state before claiming extraction jobs (`src/bioparser/worker/extract/before_claim.py` currently checks only vLLM reachability via `GET /v1/models`, #269) and separate queue-wait budgets from generation budgets (#268).
  - Enforce exclusive job claims across concurrent workers (#229) and re-queue orphaned jobs left mid-stage (#205).
- **Artifact retention and object storage:** `ArtifactStorage` (`src/bioparser/storage/protocol.py`) currently supports only local filesystem storage (`FileSystemArtifactStorage`) with no automated retention or cleanup policy (`docs/architecture.md`). Production requires lifecycle rules and, if needed, an S3/MinIO backend.

---

## 2. Ecological standardization and extensibility

Validation of in-text and table-cell evidence citations (`src/bioparser/extract/citations.py`), row-level `references`, article-level `bibliographicCitation` (#524), and the ETS v0.10 schema (`src/bioparser/ets/adapter.py`) are already implemented, while semantic standardization and broader coverage remain open:

- **Taxonomy backbone integration (#249, #250):** `scientificName` and inferred `taxonRank` currently carry `not_verified` warnings, and `taxonID` (along with unprinted `kingdom` through `genus` ranks) remains empty. Integrate a taxonomy backbone (e.g., Mammal Diversity Database or GBIF) to verify names and populate taxonomic identifiers and higher ranks.
- **Standardized mammal trait list and unit conversion (#248, #288, #289):** `traitID` and `traitValue` stay empty until a canonical trait list and unit-conversion layer are integrated into the ETS adapter (`docs/ets-adapter.md`). A stored `traitName` and a normalized `traitUnit` are copied with `not_verified` until that list verifies them. Also expand deterministic validation rules (#290) and infer paper-level numeric date order (#245).
- **Automatic PDF title extraction (#428):** Article-level `bibliographicCitation` is now extracted automatically, but document titles still have to be entered or edited manually.
- **ETS column scoping and expansion beyond the 20 core columns (#522):** The team has not yet decided which ETS columns the result row should display, which should be editable, or what exports should include (#522). `EtsRow` and the ETS adapter already support 24 additional columns (e.g., `eventDate`, `year`/`month`/`day`, coordinates, `habitat`, `country`/`countryCode`, `samplingProtocol`, `occurrenceID`, `basisOfRecord`, `age`, `morphotype`), whereas the fine-tuned model is currently trained only on the 20 core columns in `docs/annotation.md`. Expanding training data and prompts can populate these remaining context fields.
- **New ecological trait domains and DOI ingestion (#32, #27):** Extend the pipeline beyond morphological traits to additional ecological domains (e.g., diet, #32) with versioned domain schemas, and support submitting articles directly by DOI (#27).

---

## 3. Parsing and curator workflow

- **PDF parsing robustness and coverage:**
  - Enforce a page-count limit on uploads (`src/bioparser/api/uploads.py` currently caps file size at 20 MiB only) to prevent long PDFs from hitting MinerU memory limits (#407), and move a measured `MAX_MIDDLE_JSON_BYTES` cap into `WorkerSettings` (#97).
  - Support images and charts (`image_body`, `chart_body`) in the MinerU mapper (`src/bioparser/parser/backend/mineru/mapper.py`).
  - Advent 3B2 symbol-font repair (`src/bioparser/parser/advent_repair/symbol_fonts.py`) covers fonts observed so far and replaces unknown symbols with `U+FFFD`; expand the glyph mapping table and detection logic as new journal layouts are encountered.
- **Immediate abort of in-flight work on cancellation (#464):** `POST /api/jobs/{job_id}/cancel` and the UI cancel action already mark unfinished jobs `cancelled` in Postgres, but do not stop an active MinerU or vLLM run executing in the background.
- **Curator workflow improvements:**
  - Search by species name in the API and web UI (#295).
  - One-click rerun for failed jobs (#405).
  - Restore/trash support for soft-deleted jobs (`deleted_at` is already stored in Postgres, `docs/api.md`).
  - Broader dataset-level editing from the dashboard (#251), building on the existing Postgres-persisted per-job ETS edits (#511).

---

## 4. Testing and maintenance

- **End-to-end pipeline testing (#34):** CI already runs unit tests, Redis/Postgres integration tests, Playwright UI tests against fixture data, and a conditional Compose stack test (`tests/test_compose_stack.py`, without MinerU or vLLM). What remains is a deterministic full-pipeline E2E test (PDF upload -> `parser-worker` -> `extractor-worker` -> ETS output with stubbed model services) and, optionally, a separate GPU-hosted smoke test against real MinerU and vLLM models.
- **Dependency, build, and static asset hygiene:** MinerU container Python dependencies are locked via `uv.lock` (#495), while Dependabot rules and manual CI/Compose image pins still need auditing (#447), `/docs` and `/redoc` still load unpinned third-party CDN scripts (#304), and Vite native-config warnings and the duplicate frontend mock API remain to be resolved (#523).
- **Schema versioning:** Include `content_schema_version` in artifact paths (#382).

---

## 5. Longer-term ideas and explorations

The items below are not agreed requirements, but optional future directions collected by the team.

### UI and user management
- Full user accounts, admin panel, and groups with role-based access control (RBAC).
- Per-user or per-group PDF visibility (with optional shared results when PDF checksums match).
- Username/password login, password reset via email, MFA, OAuth support, and CSRF/session tokens.
- Further visual polish and broader service UP checks in the UI (not all backend services are currently surfaced).
- Permanent deletion of PDFs and their results, bulk reprocessing when parsing or extraction improves, and bulk export of all user results.
- Per-user extraction quotas/limits (especially relevant if paid cloud models are added).

### Model fine-tuning ([fine-tuning repository](https://github.com/BioParser/fine-tuning))
- Collect substantially more training data (e.g., 10x more papers) and experiment with larger models (e.g., Qwen4 35B).
- Use distillation from a stronger model (e.g., Gemini Neon) to generate candidate annotations, followed by human cross-checking and cleanup to build a high-quality training set.
- Explore additional fine-tuning techniques and hyperparameter tuning.
- Add automated regression testing to catch performance drops when evaluating new models.

### API, parsing, and inference
- **FastAPI:** Review publicly exposed endpoints (currently `/docs` and `/ready` are unauthenticated) and consider optional cloud-model pipelines (either with local MinerU parsing or without local MinerU/vLLM).
- **MinerU:** Compare `standard` vs. `advanced` tiers on papers with low F1 scores and keep up with upstream releases.
- **vLLM:** Tune serving settings, follow upstream updates, and profile performance (`https://docs.vllm.ai/en/latest/contributing/profiling/`).

### Database, caching, logging, and network security
- **Database and storage:** Evaluate storage compression for older/cold records, benchmark storing PDFs in a dedicated indexed table (separated from metadata) versus local filesystem `ArtifactStorage` (while keeping the `ArtifactStorage` protocol for S3 compatibility), add external backups, and enforce encryption at rest and in transit.
- **Grafana and logging:** Expand dashboard widgets, add Prometheus pod and hardware metrics (CPU, GPU, memory, disk) with alerts, and add audit logs for key user and admin actions (logins, uploads, downloads, deletions, permission changes).
- **Redis:** Add result caching and a force-rerun flag/button for reprocessing PDFs that already have stored results.
- **Traefik and networking:** Add stricter security rules/alerts, and consider WireGuard routing for private deployments or Cloudflare in front of public deployments.

### Client apps and integrations
- **Desktop/client app:** Check by PDF checksum before uploading to avoid redundant transfers, with credentials/tokens stored encrypted in a local SQLite database.
- **Mobile app or Discord/X bot:** Accept a PDF link or DOI, download/parse/extract it, and store results for download from the UI/client app, with abuse/spam protection and SSRF defenses when fetching external URLs or DOIs.
