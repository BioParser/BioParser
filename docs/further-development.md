\# Further development



This document summarizes the recommended next steps for BioParser based on the repository state at handover (2026-12-10). It focuses on concrete gaps relative to what is already implemented and links to relevant modules, documentation, and open GitHub issues.



\## Current state



\- \*\*Parsing \& extraction:\*\* MinerU 4.2.3 (with Advent 3B2 symbol-font repair, table-cell bounding boxes, and character edges) paired with the `default` v4 extraction pipeline, which calls a fine-tuned Qwen3.5-4B language model served via vLLM to extract 20 core ETS columns and deterministically grounds results back to text spans and table cells.

\- \*\*Backend \& storage:\*\* FastAPI, PostgreSQL with Alembic migrations and the least-privilege `bioparser\_app` database role, Redis/Dramatiq queues, separate `parser-worker` and `extractor-worker` processes, filesystem-backed artifact storage, job cancellation, soft delete, stage durations, and persisted per-job curator ETS edits.

\- \*\*Web UI:\*\* React + TypeScript application with batch PDF upload, job reuse for already-uploaded PDFs, live status tracking, editable ETS results table (CSV/JSON export), and side-by-side PDF/quotation evidence view with field-level highlights.

\- \*\*Infrastructure \& CI:\*\* Docker Compose stacks (GPU support, Traefik HTTPS/Basic Auth/rate limiting, Alloy/Loki/Grafana centralized logging), course/development OKD manifests (`manifests/`), locked MinerU image dependencies, and a full CI/CD pipeline.



\---



\## 1. Production platform and performance



The current OKD cluster configuration (`manifests/`) is intended strictly for course and development use (running CPU-only vLLM and MinerU's `basic` tier), not post-course production. The client's top priority for further development is running BioParser reliably on a permanent server.



\- \*\*Migration to a permanent GPU-backed production platform:\*\* Move from the course-time OKD setup to a permanent (preferably GPU-backed) server leveraging the existing Docker Compose configurations (`docker-compose.gpu.yml`, `docker-compose.traefik.yml`, `docker-compose.logging.yml`). GPU hosting enables MinerU's `standard` VLM tier and full 8-sample consensus extraction (`BIOPARSER\_EXTRACT\_SAMPLES=8`), and requires tuning VRAM sharing (`VLLM\_GPU\_FRACTION`, `MINERU\_VIRTUAL\_VRAM\_SIZE`).

\- \*\*Model optimization and resource efficiency:\*\* Both MinerU and the language model are computationally heavy. Evaluate quantization (e.g., FP8/AWQ), lighter models, or optimizing the number of consensus passes to reduce latency and memory footprint.

\- \*\*Production security, alerting, and user access:\*\*

&#x20; - Replace the single shared `X-API-Key` (`src/bioparser/api/auth.py`, `frontend/src/pages/ApiKeyPage.tsx`) with a model where an admin API key can create and manage per-user API keys (e.g., one key per researcher).

&#x20; - Add automated TLS certificate provisioning (ACME / Let's Encrypt, #165) and Grafana service-down alerts (#160) on the production server.

\- \*\*Queue and dependency resilience under load:\*\*

&#x20; - Account for vLLM load/busy state before claiming extraction jobs (`src/bioparser/worker/extract/before\_claim.py` currently checks only `/health`, #269) and separate queue-wait budgets from generation budgets (#268).

&#x20; - Enforce exclusive job claims across concurrent workers (#229) and re-queue orphaned jobs left mid-stage (#205).

\- \*\*Artifact retention and object storage:\*\* `ArtifactStorage` (`src/bioparser/storage/protocol.py`) currently supports only local filesystem storage (`FileSystemArtifactStorage`) with no automated retention or cleanup policy (`docs/architecture.md`). Production requires lifecycle rules and, if needed, an S3/MinIO backend.



\---



\## 2. Ecological standardization and extensibility



Validation of in-text and table-cell evidence citations (`src/bioparser/extract/citations.py`), row-level `references`, and the ETS v0.10 schema (`src/bioparser/ets/adapter.py`) are already implemented, while semantic standardization and broader coverage remain open:



\- \*\*Taxonomy backbone integration (#249, #250):\*\* `scientificName` and inferred `taxonRank` currently carry `not\_verified` warnings, and `taxonID` (along with unprinted `kingdom`–`genus` ranks) remains empty. Integrate a taxonomy backbone (e.g., Mammal Diversity Database or GBIF) to verify names and populate taxonomic identifiers and higher ranks.

\- \*\*Standardized mammal trait list and unit conversion (#248, #288, #289):\*\* `traitID`, `traitName`, `traitValue`, and `traitUnit` stay empty until a canonical trait list and unit-conversion layer are integrated into the ETS adapter (`docs/ets-adapter.md`). Also expand deterministic validation rules (#290) and infer paper-level numeric date order (#245).

\- \*\*Automatic article-level bibliographic citation and PDF title (#487, #428):\*\* Unlike in-text citations and row-level `references`, dataset-level `bibliographicCitation` still falls back to `document\_checksum` and document titles must be entered manually.

\- \*\*Expanding ETS column coverage beyond the 20 core columns:\*\* `EtsRow` and the ETS adapter already support 24 additional columns (e.g., `eventDate`, `year`/`month`/`day`, coordinates, `habitat`, `country`/`countryCode`, `samplingProtocol`, `occurrenceID`, `basisOfRecord`, `age`, `morphotype`), but the fine-tuned v4 model is trained only on the 20 core columns in `docs/annotation.md`. Expanding training data and prompts will populate these remaining context fields.

\- \*\*New ecological trait domains and DOI ingestion (#32, #27):\*\* Extend the pipeline beyond morphological traits to additional ecological domains (e.g., diet, #32) with versioned domain schemas, and support submitting articles directly by DOI (#27).



\---



\## 3. Parsing and curator workflow



\- \*\*PDF parsing robustness and coverage:\*\*

&#x20; - Enforce a page-count limit on uploads (`src/bioparser/api/uploads.py` currently caps file size at 20 MiB only) to prevent long PDFs from hitting MinerU memory limits (#407), and move a measured `MAX\_MIDDLE\_JSON\_BYTES` cap into `WorkerSettings` (#97).

&#x20; - Support images and charts (`image\_body`, `chart\_body`) in the MinerU mapper (`src/bioparser/parser/backend/mineru/mapper.py`) and join paragraphs split across tables or captions (#509; open PR #510).

&#x20; - Advent 3B2 symbol-font repair (`src/bioparser/parser/advent\_repair/symbol\_fonts.py`) covers fonts observed so far and replaces unknown symbols with `U+FFFD`; expand the glyph mapping table and detection logic as new journal layouts are encountered.

\- \*\*Immediate abort of in-flight work on cancellation (#464):\*\* `POST /api/jobs/{job\_id}/cancel` and the UI cancel action already mark unfinished jobs `cancelled` in Postgres, but do not stop an active MinerU or vLLM run executing in the background.

\- \*\*Curator workflow improvements:\*\*

&#x20; - Search by species name in the API and web UI (#295).

&#x20; - One-click rerun for failed jobs (#405).

&#x20; - Restore/trash support for soft-deleted jobs (`deleted\_at` is already stored in Postgres, `docs/api.md`).

&#x20; - Broader dataset-level editing from the dashboard (#251), building on the existing per-job persisted ETS edits (#506).



\---



\## 4. Testing and maintenance



\- \*\*End-to-end pipeline testing (#34):\*\* CI already runs unit tests, Redis/Postgres integration tests, Playwright UI tests against fixture data, and a conditional Compose stack test (`tests/test\_compose\_stack.py`, without MinerU or vLLM). What remains is a deterministic full-pipeline E2E test (PDF upload → `parser-worker` → `extractor-worker` → ETS output with stubbed model services) and, optionally, a separate GPU-hosted smoke test against real MinerU and vLLM models.

\- \*\*Dependency and static asset hygiene:\*\* MinerU container Python dependencies are now locked via `uv.lock` (#495), but Dependabot rules and manual CI/Compose image pins still need auditing (#447), and `/docs` and `/redoc` still load unpinned third-party CDN scripts (#304).

\- \*\*Schema versioning and documentation upkeep:\*\* Include `content\_schema\_version` in artifact paths (#382) and clean up/synchronize documentation (#483, e.g., outdated extractor version references in `docs/architecture.md`).

