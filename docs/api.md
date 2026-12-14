# BioParser HTTP API

Reference for clients integrating with the API container. Background: [architecture.md](architecture.md). Operational setup: [docker-compose.md](docker-compose.md).

While the API runs, **OpenAPI** and **Swagger UI** are at `/openapi.json` and `/docs`. They stay in sync with the code; when this document and OpenAPI disagree, trust OpenAPI.

## Typical workflow

1. **Submit:** `POST /api/extractions` (upload PDF and queue one job) or `POST /api/documents` then `POST /api/documents/{checksum}/jobs`.
2. **Poll:** `GET /api/jobs/{job_id}` until `status` is `done`, `failed`, or `cancelled`.
3. **Results:** `GET /api/jobs/{job_id}/ets` when `done` (not included on the status poll).

Job state lives in **Postgres**; **Redis** queues work. Parsing and extraction run in worker processes, not in the request thread. Uploads are stored by content hash so duplicate PDFs share one file but can have many jobs.

There is **no** `/api/v1` prefix.

## Conventions

### Authentication

All routes need `X-API-Key` except: `/health`, `/ready`, `/docs`, `/redoc`, `/openapi.json`, `/docs/oauth2-redirect`, and static paths under `/ui`.

- Set `BIOPARSER_API_KEY` in the environment (Compose: file `secrets/bioparser_api_key`).
- For local dev only: `BIOPARSER_AUTH_DISABLED=true` bypasses checks.
- Missing or wrong key → `401` with `{"detail":{"code":"unauthorized","message":"..."}}` and `WWW-Authenticate: ApiKey`.

### Errors

Most validation and domain failures use FastAPI's envelope:

```json
{ "detail": { "code": "invalid_pdf", "message": "File does not look like a PDF" } }
```

Upload **size** over the limit → `413` with the same JSON envelope (`{"detail":{"code":"content_too_large","message":"Content Too Large"}}`).

### Rate limiting

Only when **Traefik** is enabled ([docker-compose.md](docker-compose.md#https-and-traefik)): excess requests get `429` with `Retry-After`. Enabling Traefik stops publishing port `8080` on loopback; without Traefik, the API port on loopback is not rate-limited.

---

## HTTP contract

### Operational

#### `GET /health`

Liveness. Always `200 {"status":"ok"}` while the process runs. No dependency checks.

#### `GET /ready`

Readiness. Concurrent checks (bounded timeout, default 1s each) for Redis (authenticated `PING` via the queue client, falling back to TCP), Postgres (`SELECT 1`), and writable artifact storage; results are cached briefly (`BIOPARSER_READINESS_CACHE_TTL_SECONDS`, default 3s). All succeed → `200 {"status":"ready"}`. Any failure → `503` with:

```json
{ "detail": { "status": "not ready", "unavailable": ["redis"] } }
```

List entries in the order Redis, Postgres, storage. Misconfiguration can yield `"config"` in `unavailable`.

#### `GET /api/upload-limits`

Returns the configured upload ceiling in bytes (same limit as multipart uploads).

**Success:** `200 OK`

```json
{ "max_upload_bytes": 20971520 }
```

**Failure:** `401` if the API key is missing or invalid.

### Documents and uploads

#### `POST /api/extractions`

Submit a PDF and queue one job.

- **Request:** `multipart/form-data` with one `file` part and an optional `title`.
- **File:** must be `application/pdf`, `application/x-pdf`, `application/octet-stream`, or omitted; non-empty; start with `%PDF-`; and fit within `max_upload_bytes` (default 20 MiB, see `GET /api/upload-limits` or `BIOPARSER_MAX_UPLOAD_BYTES`). The full multipart request body allows an extra 64 KiB for multipart framing. The first failing check is the one reported.
- **Title:** surrounding whitespace and control characters are removed. It may be at most 500 UTF-16 code units after cleaning, otherwise `422 title_too_long`. A non-empty title replaces the document's stored title. A missing or blank one keeps it. The title belongs to the document and is shared by all its jobs.
- **Duplicates:** the PDF is stored once, by SHA-256. Submitting the same file again creates a new job that reuses the stored PDF.
- The document and job rows are inserted in one transaction. If the insert fails, nothing is stored.

**Success:** `202 Accepted`

```json
{
  "job_id": "b3f1c2a4-8d7e-4a65-9e31-123456789abc",
  "status": "queued"
}
```

**Failure:** errors use the `detail` envelope with a `code`.

| Status | Code | When |
|--------|------|------|
| 400 | `missing_file` | no `file` part |
| 400 | `empty_file` | the file body is empty |
| 400 | `invalid_pdf` | the body does not start with `%PDF-` |
| 400 | `invalid_content_length` | `Content-Length` is not a valid non-negative integer |
| 413 | `content_too_large` | the request or file exceeds the upload limit |
| 415 | `unsupported_content_type` | content type is not an accepted PDF or binary media type |
| 422 | `title_too_long` | title exceeds 500 UTF-16 code units after cleaning |
| 503 | | artifact storage, the database or the queue is unavailable |

#### `POST /api/documents`

Upload and store a PDF document without queueing a job.

- **Request:** `multipart/form-data` with a single `file` part and an optional `title` field.
- **Title:** the same cleaning, 500 UTF-16 code-unit limit and re-upload rules as
  `POST /api/extractions` above. A non-empty title replaces the stored title;
  omitting it or sending a blank title keeps the existing title.
- **Accepted content types:** `application/pdf`, `application/x-pdf`, `application/octet-stream`, or omitted.
- **Body checks:** Content-Length, a present `file` part, accepted media type, the size limit, a non-empty body, and the `%PDF-` magic. The first check to fail is the one reported.
- Content-addressed by SHA-256. If the document already exists, the existing metadata is returned with `200 OK`. If newly stored, returns `201 Created`.

**Success:** `201 Created` (new) or `200 OK` (already stored)

```json
{
  "checksum": "5685e2d63d2a3b750e0850b8654c06f87fe9a1b138525deef264166e4152efbc",
  "display_name": "paper.pdf",
  "upload_time": "2026-10-26T12:00:00Z",
  "size_bytes": 1048576,
  "title": "Example paper"
}
```

**Failure:** `400` (`missing_file`, `empty_file`, `invalid_pdf`, `invalid_content_length`), `413` (`content_too_large`), `415` (`unsupported_content_type`), `422` (`title_too_long`), `503` (`storage_unavailable`, `database_unavailable`).


#### `GET /api/documents`

List stored documents with metadata, ordered by `upload_time` descending.

- **Query parameters:** `limit` (1–500, default 200) and `offset` (default 0).
- **Headers:** `X-Total-Count` carries the total number of stored documents.

**Success:** `200 OK`

```json
[
  {
    "checksum": "5685e2d63d2a3b750e0850b8654c06f87fe9a1b138525deef264166e4152efbc",
    "display_name": "paper.pdf",
    "upload_time": "2026-10-26T12:00:00Z",
    "size_bytes": 1048576,
    "title": "Example paper"
  }
]
```

**Failure:** `401 Unauthorized`, `503 Database Unavailable` (`database_unavailable`).


#### `GET /api/documents/{checksum}`

Retrieve metadata for a specific stored document.

**Success:** `200 OK`

```json
{
  "checksum": "5685e2d63d2a3b750e0850b8654c06f87fe9a1b138525deef264166e4152efbc",
  "display_name": "paper.pdf",
  "upload_time": "2026-10-26T12:00:00Z",
  "size_bytes": 1048576,
  "title": "Example paper"
}
```

**Failure:**

| Status | When |
|--------|------|
| 401 | Missing or invalid API key (`unauthorized`) |
| 404 | No document with that checksum (`document_not_found`) |
| 422 | `checksum` is not a 64-character lowercase SHA-256 hex digest (`invalid_checksum`) |
| 503 | Database is unavailable (`database_unavailable`) |


#### `PATCH /api/documents/{checksum}`

Set or clear the title shared by every job of a stored PDF. The filename is kept.

**Request Body (JSON):**

```json
{
  "title": "Darwin's paper"
}
```

`title` is required. Set it to `null` or a blank string to clear it. Titles use the
same cleaning and 500 UTF-16 code-unit limit as uploads. Extra fields are rejected.

**Success:** `200 OK`, the updated document metadata, with the same fields as
`GET /api/documents/{checksum}`. `title` is `null` when cleared or never set.
Subsequent document reads and full job reads return the current title.

**Failure:**

| Status | When |
|--------|------|
| 401 | Missing or invalid API key (`unauthorized`) |
| 404 | No document with that checksum (`document_not_found`) |
| 422 | Invalid checksum (`invalid_checksum`), title exceeds 500 UTF-16 code units (`title_too_long`), or missing/invalid `title` or extra fields |
| 503 | Database is unavailable (`database_unavailable`) |


#### `GET /api/documents/{checksum}/file`

Serve raw bytes of a stored PDF document.

**Success:** `200 OK`
- Content type: `application/pdf`
- Headers:
  - `Content-Disposition: inline; filename="<ascii_fallback>"; filename*=UTF-8''<encoded_name>`
  - `Content-Security-Policy: sandbox; default-src 'none'`
  - `Cache-Control: private, max-age=31536000, immutable`

**Failure:** Same 401, 404, 422, and 503 statuses as `GET /api/documents/{checksum}`. `500` if the stored payload is corrupted.


#### `POST /api/documents/{checksum}/jobs`

Dispatch a parsing and extraction job for an already-stored document with configurable backend parameters.

- **Request Body (JSON, optional):**
```json
{
  "parser": "mineru",
  "extractor": "default"
}
```
If omitted or `{}` is sent, parameters default to `parser: "mineru"` and `extractor: "default"`.

**Success:** `202 Accepted`

```json
{
  "job_id": "b3f1c2a4-8d7e-4a65-9e31-123456789abc",
  "status": "queued"
}
```

**Failure:**

| Status | When |
|--------|------|
| 401 | Missing or invalid API key (`unauthorized`) |
| 404 | Document does not exist (`document_not_found`) |
| 422 | `checksum` invalid, or unknown `parser`/`extractor` |
| 500 | Stored job state is unreadable (`job_state_unreadable`) |
| 503 | Database or queue is unavailable (`database_unavailable`, `queue_unavailable`) |


#### `GET /api/documents/{checksum}/jobs`

List jobs for `{checksum}` (paginated via optional `limit` 1–500, default 200, and `offset`, default 0). The default row is the body of [`GET /api/jobs/{job_id}`](#get-apijobsjob_id). `?detail=full` adds `created_at`, `display_name`, `title`, `parser`, `extractor`, `document_checksum`, and the [stage times](#stage-times). `display_name` is null when the document has no name. `title` is null when no title is set. A done job does not include its ETS rows here. Those are `GET /api/jobs/{job_id}/ets`.

**Success:** `200 OK`

```json
[
  {
    "job_id": "b3f1c2a4-8d7e-4a65-9e31-123456789abc",
    "status": "queued",
    "waiting_for": null,
    "waiting_since": null
  }
]
```

**Failure:** Same 401, 404, 422, 500, and 503 statuses as `POST /api/documents/{checksum}/jobs`.


### Jobs

#### `GET /api/jobs`

List jobs across all documents, with optional query filters. The default row is the body of [`GET /api/jobs/{job_id}`](#get-apijobsjob_id). `?detail=full` adds the stored record from the job joined to its document, including its current `title`, and still omits ETS rows. `display_name` is null when the document has no name; `title` is null when no title is set.

- **Query parameters:**
  - `status` (optional): Filter by job status (`queued`, `parsing`, `parsed`, `extracting`, `done`, `failed`, `cancelled`).
  - `parser` (optional): Filter by parser name on the job row (for example `mineru`). Retired names, including `default`, still match old jobs.
  - `detail` (optional): `ets` (default) or `full`.
  - `limit` (optional, 1–500, default 200) and `offset` (optional, default 0).
- **Headers:** `X-Total-Count` carries the total matching job count.

**Success:** `200 OK`

```json
[
  {
    "job_id": "b3f1c2a4-8d7e-4a65-9e31-123456789abc",
    "status": "queued",
    "waiting_for": null,
    "waiting_since": null
  }
]
```

**Failure:**

| Status | When |
|--------|------|
| 401 | Missing or invalid API key (`unauthorized`) |
| 422 | Invalid `status` query value |
| 500 | Stored job state is unreadable (`job_state_unreadable`) |
| 503 | Database is unavailable (`database_unavailable`) |


#### `GET /api/jobs/{job_id}`

Poll a job.

**Success:** `200 OK`

```json
{
  "job_id": "b3f1c2a4-8d7e-4a65-9e31-123456789abc",
  "status": "queued",
  "waiting_for": "parser",
  "waiting_since": "2026-11-21T08:49:00Z"
}
```

- `queued`, `parsing`, `parsed`, `extracting`, and `done` return `job_id`, `status`,
  `waiting_for`, and `waiting_since`.
- `waiting_for` is set while the job cannot start because its stage's service cannot
  take it: `parser` for MinerU, `extractor` for the vLLM server. `waiting_since` is when
  that wait began. Later deferrals keep it. Both are null otherwise, and both clear when
  a worker claims the job, retries it, or marks it failed. A wait for Postgres is not
  recorded. The job fails with `deferral_expired` once the queue has deferred it for an
  hour. A retry starts that hour again and clears the wait, so the next deferral sets a
  new `waiting_since`. The job fails at the first deferral that comes about an hour
  after `waiting_since`.
- `failed` is `job_id`, `status`, `error`, and `failed_stage`. `failed_stage` is the
  status the job had when it failed: `queued`, `parsing`, `parsed`, or `extracting`.
  The parser artifact is kept exactly when that stage is `parsed` or `extracting`.
- `cancelled` is `job_id`, `status`, and `cancelled_stage`, the status the job had when
  it was cancelled, with the same four values. The parser artifact is kept by the same
  rule. A cancelled job has no error and no ETS rows. See
  [`POST /api/jobs/{job_id}/cancel`](#post-apijobsjob_idcancel).
- The ETS rows of a `done` job are `GET /api/jobs/{job_id}/ets`, in observation
  order, alongside the dataset's `bibliographicCitation` (the article citation from the
  extraction artifact, or null when the extractor did not set one) and `author` (defaulting
  to `BioParser`). Each row's `references` is the source the paper cites for that value,
  or `null` when the paper produced the measurement itself.
- `?detail=full` adds `created_at`, `display_name`, `title`, `parser`, `extractor`,
  `document_checksum`, and the [stage times](#stage-times). That read is one query, the
  job joined to its document.
  `display_name` is null when the document has no name. `title` is the document's current title, or null when no title is set. The full body has no rows.
- `error.code` is `invalid_pdf`, `parse_failed`, `extraction_failed`, `timeout`,
  `deferral_expired`, `retries_exhausted`, or `internal_error`. `deferral_expired`
  means the job waited an hour for a dependency that never answered. The code does
  not name that dependency. `retries_exhausted` means the stage was tried until
  its attempt limit.
- The response holds no storage paths. The UI reads the internal artifacts from the
  [job artifact routes](#get-apijobsjob_idartifactsparser-and-artifactsextraction).

#### Stage times

A `?detail=full` body has four timestamps. Each is set by the database in the same
statement as the status change it belongs to, and is null until then:

| Field | Set when |
|---|---|
| `parsing_started_at` | a parse attempt claims the job. A retry overwrites it. |
| `parsed_at` | the job becomes `parsed` |
| `extracting_started_at` | an extraction attempt claims the job. A retry overwrites it. |
| `finished_at` | the job becomes `done`, `failed`, or `cancelled` |

- **Parse time** is `parsed_at - parsing_started_at`, and **extraction time** is
  `finished_at - extracting_started_at` on a `done` job. A retried stage keeps the start
  of its latest attempt, so these count only the attempt that succeeded.
- **Total time** is `finished_at - created_at` on a `done` job: from the upload to the
  result. It includes the queue, any wait for MinerU or vLLM, and failed attempts.
  `created_at` is when the job was created, so a job started from a PDF already in
  BioParser counts from then, not from the PDF's first upload.
- Jobs created before these fields were added have all four null.

Example, a done job:

```json
{
  "created_at": "2026-12-07T09:58:12Z",
  "parsing_started_at": "2026-12-07T09:58:13Z",
  "parsed_at": "2026-12-07T10:00:27Z",
  "extracting_started_at": "2026-12-07T10:00:28Z",
  "finished_at": "2026-12-07T10:05:51Z"
}
```

**Failure:**

| Status | When |
|--------|------|
| 404 | no job with that id |
| 422 | `job_id` is not a version 4 UUID |
| 500 | stored job state is unreadable |
| 503 | the database is unavailable |

The status read does not load the extraction artifact. A done job returns `job_id`, `status`, `waiting_for`, and `waiting_since`.

#### `POST /api/jobs/{job_id}/cancel`

Cancel a job that has not finished. A `queued`, `parsing`, `parsed`, or `extracting` job
becomes `cancelled`. Nothing can follow `cancelled`, and the job can be deleted like a
`done` or `failed` one.

**Success:** `200 OK`, with the job as `GET /api/jobs/{job_id}` returns it:

```json
{
  "job_id": "b3f1c2a4-8d7e-4a65-9e31-123456789abc",
  "status": "cancelled",
  "cancelled_stage": "parsing"
}
```

- `cancelled_stage` is the status the job had when it was cancelled. Apart from
  `finished_at`, the stored record does not change on a cancel, so a client that has
  already read the job can apply `status` and `cancelled_stage` to it.
- `?detail=full` adds `created_at`, `display_name`, `title`, `parser`, `extractor`,
  `document_checksum`, and the [stage times](#stage-times), as on
  `GET /api/jobs/{job_id}?detail=full`.
- The status check and the write are one statement. A worker that records a result at
  the same moment either lands first, and a `done` or `failed` job then gets `409`, or
  finds the job cancelled and does not record its result.
- Work that is already running is not stopped. A parse or an extraction that ends after
  the cancel is stored but not recorded on the job. A later delivery for the job is
  skipped and logged at info level, and the job is never marked failed.
- A parser artifact the job already had stays on it. A parse that ends after the cancel
  is stored too, so another job for the same PDF and parser reuses it.
- A waiting job (`waiting_for`) stops waiting.

**Failure:**

| Status | When |
|--------|------|
| 401 | missing or invalid API key (`unauthorized`) |
| 404 | no job with that id (`job_not_found`), including a deleted one |
| 409 | the job is already `done`, `failed`, or `cancelled` (`job_already_finished`); the row stays |
| 422 | `job_id` is not a version 4 UUID (`invalid_job_id`), or `detail` is not `ets` or `full`; the row stays |
| 500 | the stored job state is unreadable (`job_state_unreadable`) |
| 503 | the database is unavailable (`database_unavailable`) |

#### `DELETE /api/jobs/{job_id}`

Delete a finished job. Only a `done`, `failed`, or `cancelled` job can be deleted: a job in
any other status still has a message in the queue and a worker that moves it on.

**Success:** `204 No Content`, with no body. The job no longer appears in `GET /api/jobs`
or `GET /api/documents/{checksum}/jobs`, and `GET /api/jobs/{job_id}` and the job's
`/ets` and `/artifacts/...` routes are `404`.

- It is a soft delete. The job row stays in the database with `deleted_at` set, so a
  later undo or trash view can bring it back. No route does that yet.
- The document, its PDF, and the parser and extraction artifacts stay in storage. Curator
  ETS cell overrides remain in the `job_ets_edits` table until a future hard-delete removes
  them. Parser and extraction artifacts are keyed by checksum and backend path segments; other jobs of the same PDF can share storage when paths match.
- The status check and the write are one statement, so a job that moves to another
  status in between is not deleted. The `jobs_deleted_at_check` constraint also keeps
  `deleted_at` off a job that is not `done`, `failed`, or `cancelled`.

**Failure:**

| Status | When |
|--------|------|
| 401 | missing or invalid API key (`unauthorized`) |
| 404 | no job with that id (`job_not_found`), including one already deleted |
| 409 | the job is not `done`, `failed`, or `cancelled` (`job_not_finished`); the row stays |
| 422 | `job_id` is not a version 4 UUID (`invalid_job_id`) |
| 503 | the database is unavailable (`database_unavailable`) |

### Results and curation

#### `GET /api/jobs/{job_id}/ets`

The ETS dataset metadata and rows for a done job, in observation order, with any saved
curator edits applied. Returned with `Cache-Control: no-store`.

**Success:** `200 OK`

```json
{
  "bibliographicCitation": null,
  "author": "BioParser",
  "rows": []
}
```

**Failure:**

| Status | When |
|--------|------|
| 404 | no job with that id |
| 409 | the job is not done (`artifact_not_available`) |
| 422 | `job_id` is not a version 4 UUID |
| 500 | stored job state is unreadable, or the extraction artifact is missing or invalid (`artifact_invalid`) |
| 503 | the database is unavailable, or artifact storage is unavailable |

The file read and the mapping run off the event loop. Curator overrides in Postgres are
merged into `rows`. The extraction artifact is unchanged.

`?source=true` returns the same body with rows straight from extraction (no curator
overrides). The edit UI uses this to compare typed values with extractor output.

Merged rows drop extractor warnings on overridden cells, add an informational
`hand_edited:<column>` code per hand-edited column, and re-run numeric, date,
range, coordinate, and country-code checks on the edited values.

#### `PATCH /api/jobs/{job_id}/ets/edits`

Persist curator overrides on ETS cells for a **done** job. Each item in `edits` names
`observation_index` (0-based, in observation order), `column` (ETS data column, e.g. `class`
for taxon class), and `value`:

| `value` | Meaning |
|---------|---------|
| `null` | Drop the stored override; merged cell returns to the extractor value. |
| `""` | Upsert an empty override (merged cell empty even when extraction had a value). |
| other string | Upsert that override. When it equals the extractor cell, stored as `null` instead. |

**Success:** `200 OK`, `{"applied": <number of items in the request>}`

Refetch `GET /api/jobs/{job_id}/ets` for the merged rows. Same failure codes as GET `/ets`,
plus `422` with `invalid_ets_edit` when an index, column, or value is not allowed.

#### `GET /api/jobs/{job_id}/artifacts/parser` and `/artifacts/extraction`

Internal routes for the BioParser UI (OpenAPI tag `internal`): a PDF viewer needs the
bounding boxes of the parser artifact, and an evidence view needs the extraction artifact.
API clients use `GET /api/jobs/{job_id}` instead. The body is the artifact exactly as the
worker stored it (`application/json`). Its shape follows its `schema_version` and can
change.

| Route | Available when the job is |
|-------|---------------------------|
| `.../artifacts/parser` | `parsed`, `extracting`, `done`, or `failed`/`cancelled` after its parse |
| `.../artifacts/extraction` | `done` |

- The route loads the stored bytes through async storage and does not parse them: the worker
  validated them before it recorded the ref, and a parser artifact can be several MB.
- `Cache-Control: private, max-age=31536000, immutable`. A job's parser and extraction
  artifacts never change: workers write them once via `store()`, and the job keeps the
  same ref.
- The PDF bytes are at `GET /api/documents/{checksum}/file`, not on these routes.

**Failure:**

| Status | When |
|--------|------|
| 404 | no job with that id (`job_not_found`) |
| 409 | the job has no such artifact (`artifact_not_available`); its status tells whether it can still come |
| 422 | `job_id` is not a version 4 UUID (`invalid_job_id`) |
| 500 | stored job state is unreadable, or the stored artifact is missing or invalid |
| 503 | database or artifact storage is unavailable |

### Web UI (static)

#### `GET /ui`

The web UI, built from `frontend/` (see the README). Set `BIOPARSER_UI_DIST_PATH` to the
built files (`frontend/dist`); the API image sets it. Without it, every `/ui` path is `404`.

- `/ui` redirects to `/ui/`.
- A path under `/ui/` that names a built file returns that file. Files under `assets/` are
  cached for a year (`immutable`): their names hold a content hash.
- Any other path returns `index.html` (`Cache-Control: no-cache`), so a deep link such as
  `/ui/jobs/{job_id}` loads the app. A missing file under `assets/` is `404`.
- Not in the OpenAPI schema.
- No API key on static files; the SPA sends `X-API-Key` on data requests.

---

## Try it locally

Start the API with `uv run bioparser`, or use the Compose stack from the [README](../README.md). Then:

```sh
KEY=$(cat secrets/bioparser_api_key)   # or set BIOPARSER_AUTH_DISABLED=true for a throwaway run
curl -s localhost:8080/health
curl -s -H "X-API-Key: $KEY" -F file=@tests/parser/fixtures/plos-biology-3000248.pdf localhost:8080/api/extractions
curl -s -H "X-API-Key: $KEY" localhost:8080/api/jobs/<job_id>
```

A job stays `queued` unless a parser worker is running. The ETS body needs a finished job.
