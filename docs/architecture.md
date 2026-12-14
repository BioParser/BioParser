# Architecture

BioParser is a locally hosted service that extracts mammal traits from scientific articles. A client submits a PDF and polls an asynchronous job. The article is parsed into traceable content blocks, a local model extracts observations, and the API maps them to Ecological Trait Data Standard (ETS) rows.

Design goals:

- Run without external AI services.
- Keep every extracted observation traceable to its source text.
- Keep large files out of the job queue.
- Keep parsing, model inference and ETS conversion independently replaceable.
- Run locally with Docker Compose and on OKD.

## System overview

```mermaid
flowchart TB
    Client[API client]
    API[API container<br/>FastAPI and ETS adapter]
    Redis[(Redis<br/>queue)]
    Postgres[(Postgres<br/>job state)]
    Store[(Artifact storage<br/>volume or PVC)]
    Parser[Parser worker]
    MinerU[MinerU service<br/>layout models]
    Extractor[Extractor worker<br/>local model and validator]

    Client -->|submit PDF / poll| API
    API -->|enqueue| Redis
    API -->|read and write job state| Postgres
    API <-->|PDFs and results| Store
    Redis -->|parse job reference| Parser
    Parser -->|PDF| MinerU
    Parser -->|parser artifact| Store
    Parser -->|update job state| Postgres
    Parser -->|enqueue extraction| Redis
    Redis -->|extraction reference| Extractor
    Extractor -->|update job state| Postgres
    Extractor -->|extraction artifact| Store
    API -->|ETS JSON| Client
```

| Component | Responsibility |
|-----------|----------------|
| API | Public HTTP contract, upload validation, job status, ETS output. Never parses or runs a model in a request. |
| Redis | Job queue with retries and timeouts. Messages carry only a job ID. |
| Postgres | One `jobs` row per job, plus document metadata and curator edits. |
| Artifact storage | PDFs, parser artifacts and extraction artifacts, behind one storage interface. |
| Parser worker | Sends the PDF to MinerU and stores the parser artifact. Knows nothing about ETS or the model. |
| MinerU | PDF layout service. The only parser component that needs a GPU. See [parser.md](parser.md). |
| Extractor worker | Runs the local model on the parser artifact, validates the result and stores it. |
| `migrate` | One-shot container that creates or upgrades the database schema before the API and workers start. |

Neither Redis nor Postgres holds PDF bytes or model output. The API and workers connect to Postgres as the restricted `bioparser_app` role. Only `migrate` uses the superuser. Passwords are Docker secrets mounted as files, never environment variables.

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
    API->>Store: Store PDF
    API->>Postgres: Insert document and job
    API->>Redis: Enqueue job id
    API-->>Client: 202 Accepted + job_id

    Redis-->>Parser: Parse job
    Parser->>Store: Load PDF
    Parser->>Parser: Parse and validate blocks
    Parser->>Store: Store parser artifact
    Parser->>Postgres: Update job state
    Parser->>Redis: Enqueue extraction

    Redis-->>Extractor: Extraction job
    Extractor->>Store: Load parser artifact
    Extractor->>Extractor: Infer and validate observations
    Extractor->>Store: Store extraction artifact
    Extractor->>Postgres: Record result

    loop Until terminal state
        Client->>API: GET /api/jobs/{job_id}
        API-->>Client: Current state
    end

    Client->>API: GET /api/jobs/{job_id}/ets
    API->>Store: Load extraction artifact
    API->>API: Map observations through ETS adapter
    API-->>Client: ETS JSON
```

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

- **Duplicate delivery is safe.** Every state change is one database statement that matches only the status it expects. A repeated or late message changes nothing.
- **Cancelling does not stop running work.** A parse or extraction already in progress is not killed. It finishes, but its result is not recorded on the cancelled job. Stopping running work on cancel is a possible future improvement.
- **Waiting is visible.** When MinerU or vLLM cannot take a job yet, the worker defers it and records `waiting_for` on the job, so the API can show why nothing is moving. A deferral that lasts too long fails the job as `deferral_expired`.
- **Deleting is soft.** `DELETE /api/jobs/{job_id}` hides a finished job. Its row, document and artifacts stay.
- **Stage timestamps** (`parsing_started_at`, `parsed_at`, `extracting_started_at`, `finished_at`) come from the database clock. The columns and their constraints are defined in `bioparser.db.jobs`.

## Artifacts and storage

Every stored artifact is a file with a schema version and metadata (`ArtifactMetadata`): its path, media type, creator, creation time, size, and a checksum of the bytes.

| Artifact | Written by | Path |
|----------|-----------|------|
| Uploaded PDF | API | `pdf/<pdf-checksum>` |
| Parser artifact | Parser worker | `pdf/<pdf-checksum>/parsed/<parser segments>` |
| Extraction artifact | Extractor worker | `<parser artifact path>/extracted/<extractor segments>` |

Paths are deterministic. They are built from the PDF's SHA-256 and the pipeline configuration (parser name, version and tier, extractor name and version), so the same input gives the same path and a stored result can be reused. Changing a version or a setting gives a new path, so old results are never reused by mistake. Parser artifacts are shared between jobs for the same PDF. Each job gets its own extraction artifact, because the default extractor adds the job ID to its path.

Rules that matter when you touch paths:

- Build paths with the builders in `bioparser.artifact_paths`, never by string formatting.
- A path has a strict allowed character set and length limit, validated in one place, which also blocks path traversal.
- Queue messages carry no paths. Workers read `document_checksum`, `parse_result_ref` and `extract_result_ref` from the job row. `extract_result_ref` is set only when the job is `done`.
- Uploaded filenames are metadata only and are never used as storage paths.

The `ArtifactStorage` protocol (`store`, `retrieve`, `retrieve_metadata`, `exists`) hides where bytes live. The shipped implementation writes to a directory: a named volume in Compose, a persistent volume on OKD. A write is atomic, and an existing artifact is never overwritten. An S3-compatible backend can implement the same interface without changing the pipeline.

## Data flow between stages

```mermaid
flowchart LR
    PDF[PDF]
    Parsed[Parser artifact]
    Canonical[Extraction artifact]
    ETS[ETS rows]

    PDF -->|parser| Parsed
    Parsed -->|extractor| Canonical
    Canonical -->|ETS adapter| ETS

    Parsed -. block ranges .-> Canonical
    Canonical -. provenance .-> ETS
```

- The **parser artifact** holds ordered content blocks. Each block has an ID, type, page, text and source coordinates. Format: [parser-artifact.md](parser-artifact.md).
- The **extraction artifact** holds one observation per measurement. Each field keeps the printed text and a character range in a parser block. A field that cannot be located is not stored. Format: [extraction-artifact.md](extraction-artifact.md).
- The **ETS adapter** turns observations into the rows users see and warns about doubtful values. A stored `traitUnit` warns `not_verified:traitUnit`. `traitID` and `traitValue` stay empty until a later lookup. Rules: [ets-adapter.md](ets-adapter.md).

The extractor worker validates every artifact before storing it, whichever extractor produced it. A mismatch between a range and the text it names fails the job. The worker never repairs a field.

## Extraction defaults

New jobs use the `mineru` parser and the `default` extractor. The GPU stack samples several passes and keeps what enough passes agree on. The CPU stack makes a single pass. See [extractor.md](extractor.md).

## Health and readiness

The API and both workers expose `/health` (the process is alive). The API also exposes `/ready`, which checks that Redis, Postgres and the artifact storage path are reachable. Workers do not expose `/ready`. When MinerU or vLLM cannot take a job, the worker defers it instead. Checks time out after `BIOPARSER_DEPENDENCY_CHECK_TIMEOUT_SECONDS` and do not expose secrets.

## Deployment

- **Docker Compose** runs every service on one host, with a named volume for artifacts. See [docker-compose.md](docker-compose.md).
- **OKD** runs the API and workers as separate workloads with independent scaling. Only MinerU and vLLM are scheduled on GPU nodes. Artifacts live on a shared persistent volume, never in pod-local storage. See [../manifests/README.md](../manifests/README.md).

## Cross-cutting requirements

- Logs carry job, document, artifact, parser, model and schema identifiers.
- File size, processing time and retry limits protect the service.
- Configuration and errors never expose secrets.
- Tests can replace the queue, job queries and storage with in-memory stand-ins. Integration tests cover real Redis, Postgres and storage.
- A production deployment needs an artifact retention and deletion policy.

## Extending

The public job workflow stays the same when you replace a parser, storage backend or model runtime. Other trait domains and new ETS versions plug in the same way.
