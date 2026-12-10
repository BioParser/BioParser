# BioParser architecture

## Purpose and scope

BioParser is a locally hosted service for extracting mammal traits from scientific
articles. Clients submit a digital born PDF and poll an asynchronous job. The article
is parsed into traceable content blocks, a local model extracts canonical observations,
and the API maps validated observations to Ecological Trait Data Standard (ETS) output.

The system must:

- run without external AI services
- keep every extracted observation traceable to its source
- avoid transporting large files through the job queue
- keep parsing, model inference, and ETS conversion independently replaceable
- run locally with Docker Compose and on OpenShift.

Scanned PDFs and OCR are not part of the initial proof of concept.

## System overview

```mermaid
flowchart TB
    Client[API client]
    API[API container<br/>FastAPI and ETS adapter]
    Redis[(Redis<br/>queue)]
    Postgres[(Postgres<br/>job state)]
    Store[(Artifact storage<br/>volume, PVC, or object store)]
    Parser[Parser worker container<br/>PDF parser]
    MinerU[MinerU container<br/>layout models]
    Extractor[Extractor worker container<br/>local model and validator]

    Client -->|submit PDF / poll| API
    API -->|enqueue| Redis
    API -->|read and write job state| Postgres
    API <-->|PDFs and results| Store
    Redis -->|parse job reference| Parser
    Parser -->|PDF / middle.json| MinerU
    Parser -->|parser artifact| Store
    Parser -->|update job state| Postgres
    Parser -->|enqueue extraction| Redis
    Redis -->|extraction reference| Extractor
    Extractor -->|update job state| Postgres
    Extractor -->|canonical observations| Store
    API -->|ETS JSON| Client
```

Redis is the job queue. Queue messages carry only a job ID and a schema version.
Postgres holds one `jobs` row per job. The row points at its document with
`document_checksum` and stores the later artifact paths (`parse_result_ref`,
`extract_result_ref`). The uploaded PDF is `pdf/<document_checksum>`, built with
`pdf_path`. The API and both workers
read and write those rows. Neither Redis nor Postgres holds PDF bytes or model
results; those stay in artifact storage.

Compose gives the API and both workers `BIOPARSER_DATABASE_URL` as the
`bioparser_app` login. That role is not a superuser and cannot create roles
or databases. Its password is the Docker secret `postgres_app_password`, not the
superuser password. Compose mounts each password as a file under `/run/secrets`.
The URLs, the environment and `docker inspect` hold no password. A one-shot `migrate` container logs in as `bioparser`, creates or
upgrades the tables, and then creates `bioparser_app`. It runs from its own
image, which installs only the migration libraries. The API and the workers
start after that exit and do not migrate themselves.

## Components

### API

FastAPI owns the public HTTP contract:

- `POST /api/extractions` stores a PDF, inserts its document and a job in one transaction, and queues that job
- `POST /api/documents`, `GET /api/documents`, `GET/PATCH /api/documents/{checksum}`, and `GET /api/documents/{checksum}/file` manage stored PDFs and their titles, and `POST/GET /api/documents/{checksum}/jobs` start or list jobs for a stored PDF
- `GET /api/upload-limits` reports the configured upload size limit
- `GET /api/jobs` and `GET /api/jobs/{job_id}` list and poll jobs
- `GET/PATCH /api/jobs/{job_id}/ets` read and persist curator edits to a done job's ETS rows
- `GET /api/jobs/{job_id}/artifacts/parser` and `/artifacts/extraction` serve stored JSON artifacts for the web UI
- `POST /api/jobs/{job_id}/cancel` cancels a job that has not finished. It does not stop work that is already running
- `DELETE /api/jobs/{job_id}` soft-deletes a done, failed or cancelled job: it leaves the job lists, and its row, document and artifacts stay
- `/ui` serves the built web UI when `BIOPARSER_UI_DIST_PATH` is set
- `/health` for process liveness
- `/ready` a readiness endpoint for Redis, Postgres, and artifact storage availability

It validates and stores uploads before enqueueing work. Parsing and inference never run
in the request process. A separate, versioned API module maps canonical observations to
ETS deterministically.

### Queue and storage

Redis carries job references, retries, and timeouts. It is not an artifact
archive. PDFs and versioned outputs live behind an artifact storage interface:

- a named volume in Docker Compose
- a shared persistent volume on OpenShift
- an S3 compatible backend such as MinIO if shared storage is unavailable

### Job state

- **Table:** `jobs`, one row per `job_id`. The `Job` class in `bioparser.db.jobs`
  is that table. The API and both workers query it, and Alembic diffs the class
  when generating a revision.
- **Writes:** a claim, a recorded result, a failure, a recorded wait, and a cancel
  are each one statement. The statement changes its own columns and matches only a status
  that may make that change. No matching row leaves the job as it is. `created_at`
  and `updated_at` are set by the database. The update trigger sets `updated_at`.
- **Stage times:** the same statements set `parsing_started_at` and
  `extracting_started_at` (each claim, so a retry overwrites them), `parsed_at`, and
  `finished_at` (done, failed, or cancelled), from the database clock. A check
  constraint keeps each one empty until the job has reached its status. `updated_at`
  cannot stand in for them: it changes on every write. Rows older than these columns
  keep them empty.
- **Waits:** when MinerU or vLLM cannot take the job, the stage defers it and
  records `waiting_for` (`parser` or `extractor`). It sets `waiting_since` only if it
  is empty, and writes nothing when the row already records that wait. The status and
  the claim counts stay as they are. A claim, a failure, or a cancel clears both
  columns in the same statement. A retry before the claim clears them with
  `clear_waiting`, because the retry also starts the queue's deferral hour again. A
  deferral because Postgres is not reachable writes nothing. The API
  cannot reach MinerU or vLLM, so these columns are how it shows the wait.
- **Retention:** a row stays until something deletes it.
- **Timeouts:** a driver failure, including one raised by a statement inside
  the transaction, reports `DatabaseError`. The message names the driver error
  type and not the URL.

### Workers

The CPU oriented parser worker reads a PDF artifact, invokes the selected parser, stores
a validated parser artifact, and updates job state. It has no dependency on ETS or the
language model. The `mineru` backend sends the PDF to a separate MinerU service, which
holds the layout models and is the only parser part that needs a GPU.

The independently deployable extractor worker consumes parser artifacts, runs the local
model, and stores the result. An extractor returns the whole extraction artifact. An
extractor drops what it cannot ground. Before storing, the worker checks the artifact against its
schema, checks that it names the extractor and version the job runs, and checks every
range against the slice it names. A failure fails the job. The worker does not drop or
repair a field. It may have separate memory and GPU
requirements.

Worker liveness

- Liveness (`/health` on `BIOPARSER_LIVENESS_PORT`, default `8081`): a lightweight HTTP
  liveness probe served on a dedicated thread so long-running jobs do not block it.
- Workers do not expose a `/ready` endpoint. When MinerU or vLLM is unavailable, the
  worker defers jobs before claiming them and records `waiting_for` / `waiting_since` in
  Postgres.

## Processing sequence

```mermaid
sequenceDiagram
    actor Client
    participant API as FastAPI
    participant Store as Artifact storage
    participant Redis
    participant Postgres
    participant Parser as Parser worker
    participant Extractor as Extractor worker

    Client->>API: POST /api/extractions (PDF)
    API->>API: Validate and calculate checksum
    API->>Store: Store PDF artifact
    API->>Postgres: Insert document and job
    API->>Redis: Enqueue job id
    API-->>Client: 202 Accepted + job_id

    Redis-->>Parser: Parse job
    Parser->>Store: Load PDF artifact
    Parser->>Parser: Parse and validate blocks
    Parser->>Store: Store parser artifact
    Parser->>Postgres: Update job state
    Parser->>Redis: Enqueue extraction

    Redis-->>Extractor: Extraction job
    Extractor->>Store: Load parser artifact
    Extractor->>Extractor: Infer and validate canonical observations
    Extractor->>Store: Store canonical observation artifact
    Extractor->>Postgres: Record extraction result

    loop Until terminal state
        Client->>API: GET /api/jobs/{job_id}
        API->>Postgres: Read job state
        API-->>Client: Current state
    end

    API->>Store: Load canonical observations
    API->>API: Map observations through ETS adapter
    API-->>Client: ETS JSON
```

The parser-only path terminates successfully after storing the parser artifact.
The extractor and ETS steps are added without changing PDF submission or job polling.

## Job lifecycle

```mermaid
stateDiagram-v2
    [*] --> queued: Upload stored and job enqueued
    queued --> parsing: Worker claims job
    queued --> failed: Unprocessable queue message
    parsing --> parsed: Parser artifact stored
    parsing --> parsing: Retry after an unexpected error
    parsing --> failed: Permanent failure, retry limit, or timeout
    parsed --> extracting: Extractor claims job
    parsed --> failed: Extract queue gives up before claiming
    extracting --> done: Observations stored
    extracting --> failed: Permanent failure
    queued --> cancelled: Curator cancels
    parsing --> cancelled: Curator cancels
    parsed --> cancelled: Curator cancels
    extracting --> cancelled: Curator cancels
    done --> [*]
    failed --> [*]
    cancelled --> [*]
```

A cancel does not stop a parse or an extraction that is already running. Every worker
write matches only the status its stage claimed, so the cancelled job keeps its status:
a later delivery is skipped, and a result that arrives after the cancel is not recorded.

Workers tolerate duplicate delivery without corrupting completed jobs. Retries and
timeouts are bounded, and API errors do not expose secrets or stack traces.

## Data contracts and provenance

All stored structured artifacts have an explicit schema version. Artifacts are identified
and transferred across workers using typed references and metadata rather than transport paths.

### Artifact metadata and contracts

Artifacts across the pipeline (raw PDF uploads, parser outputs, and extractor observations)
are addressed by stable artifact paths using typed Pydantic models:

- `ArtifactMetadata` (`schema_version = "1"`): stores artifact identity and provenance:
  - `artifact_path`: the artifact's key. See [Artifact paths](#artifact-paths).
  - `media_type`: MIME media type (`application/pdf`, `application/json`, etc.).
  - `creation_info`: timestamp (`created_at` in UTC) and creator identifier (`created_by`).
  - `content_schema_version`: explicit schema version of structured content where applicable
    (e.g., `"4"` for parser artifacts, `"2"` for extraction artifacts, `"1"` for ETS edits;
    omitted for raw PDFs).
  - `size_bytes`: payload size in bytes (auto-populated and verified by storage).
  - `checksum`: SHA-256 hex digest of the payload bytes (auto-populated and verified by storage).
- `StoredArtifact`: composite container bundling raw `content` (`bytes`) and `metadata` (`ArtifactMetadata`).

Queue messages carry no artifact paths. Workers read them from the job state record.

### Artifact paths

An artifact path is the key an artifact is stored under. It is deterministic: the storing
component (API or worker) builds it from the content checksum and the pipeline
configuration, so the same input always gives the same path and a stored artifact can be
reused.

Rules (`validate_artifact_path` in `bioparser.artifact_paths`):

- Segments are separated by a single `/`. No empty segments, and no leading or trailing `/`.
- No `.` or `..` segments.
- Each segment is at most 200 characters of `A-Z a-z 0-9 _ . -`.
- The whole path is at most 512 characters.

Storage and job state both validate paths with these rules. Storage raises
`StoragePathTraversalError` for a `.` or `..` segment and `InvalidArtifactPathError` for
any other violation.

Convention:

| Artifact | Path | Builder |
|---|---|---|
| Uploaded PDF | `pdf/<pdf-checksum>` | `pdf_path(checksum)` |
| Parser artifact | `pdf/<pdf-checksum>/parsed/<backend-segments>` | `parse_result_path(checksum, segments)` |
| Extraction artifact | `<parse-result-path>/extracted/<extractor-segments>` | `extract_result_path(parse_result_ref, segments)` |
| Curator ETS edits | `jobs/<job-id>/ets-edits` | `ets_edits_path(job_id)` |

- `<pdf-checksum>` is the sha256 of the PDF bytes, from `bioparser.hashing`.
- `<backend-segments>` and `<extractor-segments>` are defined by each parser or extractor
  via `artifact_path_segments(job)` on `PdfParser` and `Extractor`. Typically this starts
  with the backend name and its version from `bioparser.parser_names.PARSER_VERSIONS` or
  `bioparser.extractor_names.EXTRACTOR_VERSIONS`, followed by any configuration or job-scoped
  segments (for example, `mineru/8/standard` for MinerU's
  `standard` tier, or `default/5/<job-id>` for the default extractor).
- Because the default extractor includes `<job-id>`, each job stores its own
  result and runs extraction again even when an earlier job already extracted that parse, while
  a retry of the same job keeps its path and reuses any stored result for that job. Parsers do
  not include `<job-id>`, so parses stay shared across jobs for the same PDF and parser settings.
  Bumping a backend's version or changing its segments gives a new path so older results are not
  reused.
- Every backend and extractor segment must be a valid path segment (legal characters only, at most
  200 characters, never `.` or `..`); invalid or over-length segments are rejected rather than
  hashed.
- Parser paths are capped at 256 characters (half of the 512-character full artifact path limit)
  so extraction suffixes always have equal room under `/extracted/`. When valid segments combine
  into a path exceeding 256 characters (parser) or 512 characters (extraction), those segments are
  replaced by a single sha256 hex digest segment of the JSON-encoded segment list.
- The extraction path starts from the job's `parse_result_ref`, so it keeps every segment
  of that parse, including a MinerU tier. The extractor worker runs the extractor named
  on the job and checks the artifact's recorded version against
  `bioparser.extractor_names.EXTRACTOR_VERSIONS` when the extraction runs. The job does not
  store that version. New jobs name the extractor `default`, whose version is `5`. A version bump changes that job's
  path, so a retry does not reuse the result stored under the old version. The builders
  live in `bioparser.artifact_paths`.
- Build paths with the builders, never by string formatting. Each builder argument must be
  a single valid segment, so a value like `a/b` cannot change the shape of the path.

Job state holds the document checksum and the artifact paths, typed `ArtifactPath`:

| Field | Type | Set |
|---|---|---|
| `document_checksum` | sha256 hex | Always. The document this job belongs to. The PDF is `pdf_path(document_checksum)`. |
| `parse_result_ref` | `ArtifactPath \| None` | In `parsed`, `extracting` and `done`. Also on `failed` and `cancelled` when `failed_stage` or `cancelled_stage` is `parsed` or `extracting`. `None` in `queued` and `parsing`, and on `failed` and `cancelled` when that stage is `queued` or `parsing`. |
| `extract_result_ref` | `ArtifactPath \| None` | Set only in `done`. `None` in every other status. |
| `failed_stage` | `queued`, `parsing`, `parsed`, or `extracting` | Set only when `status` is `failed`. It is the status the job had when it failed. |
| `cancelled_stage` | `queued`, `parsing`, `parsed`, or `extracting` | Set only when `status` is `cancelled`. It is the status the job had when it was cancelled. |
| `waiting_for` | `parser` or `extractor` | Set while the stage's service cannot take the job and the job is deferred. `parser` only in `queued` or `parsing`, `extractor` only in `parsed` or `extracting`. Cleared by a claim, a retry, a failure, or a cancel. |
| `waiting_since` | timestamp | Set together with `waiting_for`: when that wait began. A later deferral keeps it. |
| `parsing_started_at` | timestamp | When the latest parse claim started. Not in `queued`. |
| `parsed_at` | timestamp | When the job became `parsed`. Not in `queued` or `parsing`. |
| `extracting_started_at` | timestamp | When the latest extraction claim started. Only from `extracting` on. |
| `finished_at` | timestamp | When the job became `done`, `failed`, or `cancelled`. Only in those statuses. |

Queue messages carry only `job_id`. Workers read the checksum and the result paths from job state.

### Artifact storage interface

The `ArtifactStorage` protocol abstracts storage operations so components remain completely
independent of local paths or cloud storage SDKs:

- `store(content, metadata) -> str`
- `replace(content, metadata) -> str`
- `retrieve(artifact_path) -> bytes`
- `retrieve_metadata(artifact_path) -> ArtifactMetadata`
- `retrieve_artifact(artifact_path) -> StoredArtifact`
- `exists(artifact_path) -> bool`

The `FileSystemArtifactStorage` implementation stores artifacts inside a configurable root
directory using an atomic layout (`{artifact_path}.{blob_id}.data` and `{artifact_path}.meta.json`).
Payloads are written as immutable blobs first, followed by an atomic link (`store`, on creation)
or atomic rename (`replace`, for mutable curator overlays such as `jobs/<job-id>/ets-edits`)
of the metadata JSON file as the single commit point. If the artifact already exists on `store`,
an error is natively raised. This guarantees that simultaneous writes cannot interleave
or mismatch payload and metadata, eliminates fragile lock files, and allows readers to safely resolve the exact
committed blob. Corrupted metadata or mismatched content sizes are detected and raised as `StoragePayloadError`.
Artifact paths are strictly validated using an allowlist regex and verified
via `is_relative_to` to prevent path traversal outside the storage root. Concurrent
`PATCH /api/jobs/{job_id}/ets` read-modify-write cycles are serialized per job inside the
API process (assuming a single-worker API deployment; scaling to multiple API workers or
replicas requires cross-process locking or compare-and-swap on `replace`). Future
S3-compatible backends implement the same interface without changing pipeline contracts.

### Parser artifact

A parser artifact contains the checksum, parser and schema versions,
and ordered content blocks. Each block has a stable ID, type, page number, text, and
source coordinates.

### Canonical extraction artifact

A finished extraction stores one observation per measurement. Each paper field keeps the printed text and a character range in a parser block. A field that cannot be located is not stored, and an observation missing a required field is dropped by its extractor.

The stored file checks shape only. `verbatimTraitName` is required. `verbatimScientificName` is omitted when the paper does not print a subject. `verbatimTraitValue` is required unless the observation has a minimum or a maximum. `traitCode` is optional. Text is a non-empty string, and a range is ordered. The worker checks every range against the slice it names before storing, for any extractor. A mismatch fails the job. An unresolved name and a unit that cannot be converted are still stored. The file does not decide whether a measurement is good enough to show.

The ETS adapter is the quality gate for what a user is shown. It copies printed tokens onto the row and warns when a value fails its check. A stored `scientificName` is copied and warns `not_verified:scientificName` until a taxonomy hit replaces it. `traitName`, `traitID`, `traitValue`, and `traitUnit` stay empty until a later lookup. It does not drop the row. An extractor may check a field while it is still working, and drop or repair it before storing. It does not have to. The stored file can hold a reading the row does not copy.

The field list and the evidence rules are in [extraction-artifact.md](extraction-artifact.md). What the ETS adapter derives is in [ets-adapter.md](ets-adapter.md).

```mermaid
flowchart LR
    PDF[PDF artifact]
    Parsed[Parser artifact<br/>schema vN]
    Canonical[Canonical observations<br/>schema vN]
    ETS[ETS response<br/>standard version N]

    PDF -->|PDF parser| Parsed
    Parsed -->|local extraction model| Canonical
    Canonical -->|ETS adapter| ETS

    Parsed -. block ranges .-> Canonical
    Canonical -. provenance .-> ETS
```

## Deployment

### Docker Compose

Docker Compose runs FastAPI, Redis, the parser worker, the extractor worker, and
shared artifact storage. Services use versioned images and environment configuration.
Model weights come from local infrastructure. Workers do not download from external AI
services at runtime.

### OpenShift

The API and workers are separate OpenShift workloads with independent scaling and
resource limits. Only workers that need a GPU are scheduled onto GPU nodes.
Configuration covers Redis, storage claims, secrets, liveness, and readiness. Shared
artifacts never rely on pod local storage.

## Cross cutting requirements

- Logs include relevant job, document, artifact, parser, model, and schema identifiers.
- File size, page count, processing time, and retry limits protect the service.
- Uploaded filenames are metadata only and are never used directly as storage paths.
- Configuration and errors do not expose secrets.
- Tests can replace the queue, job queries, and storage with in-memory stand-ins.
- Integration tests cover the real Redis queue, Postgres job rows, and shared storage path.
- Production requires an artifact retention and deletion policy.

## Evolution points

Without changing the public job workflow, the system can replace parsers, storage, or
model runtimes. It can add OCR and table extraction, support domains such as diet, and
add new ETS versions or other output adapters.
