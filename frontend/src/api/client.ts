import { clearApiKey, getApiKey } from "./apiKey";
import type { components, paths } from "./schema";

type Schemas = components["schemas"];

// The header the API reads the key from (API_KEY_HEADER in src/bioparser/api/auth.py).
const API_KEY_HEADER = "X-API-Key";
export type ErrorCode = Schemas["ErrorDetail"]["code"];
export type AcceptedJobResponse = Schemas["AcceptedJobResponse"];
// JobStatusResponse is a union in Python, not a model, so it has no entry in the schemas.
export type JobStatusResponse =
  paths["/api/jobs/{job_id}"]["get"]["responses"][200]["content"]["application/json"];
export type DocumentMetadataResponse = Schemas["DocumentMetadataResponse"];
export type CreateJobRequest = Schemas["CreateJobRequest"];
export type UploadLimitsResponse = Schemas["UploadLimitsResponse"];
export type Observation = Schemas["Observation"];
export type TextRange = Schemas["TextRange"];
export type ParserArtifact = Schemas["ParserArtifact"];
export type ParseProblem = Schemas["ParseProblem"];
export type ExtractionArtifact = Schemas["ExtractionArtifact"];
// A done job's results: one ETS row per observation, in observation order.
export type EtsRowsResponse = Schemas["EtsRowsResponse"];
export type EtsRow = Schemas["EtsRow"];
// One job with the stored record, which the API returns for detail=full.
export type JobStatusFullResponse =
  | Schemas["JobFullResponse"]
  | Schemas["FailedJobFullResponse"]
  | Schemas["CancelledJobFullResponse"];
// The body of a cancel: the job with the stage it was cancelled at, and the stored record.
export type CancelledJobFullResponse = Schemas["CancelledJobFullResponse"];
// The dashboard reads the stored record, which the list returns for detail=full.
export type JobList = JobStatusFullResponse[];
export type JobStatus = JobList[number]["status"];

const jobListTotals = new WeakMap<JobList, number>();

export function jobListTotalCount(list: JobList | undefined): number | null {
  return list ? (jobListTotals.get(list) ?? null) : null;
}

export async function listJobs(
  status: string,
  parser: string,
  signal?: AbortSignal,
  options?: { limit?: number; offset?: number },
): Promise<JobList> {
  const params = new URLSearchParams();
  params.set("detail", "full");
  if (status) params.set("status", status);
  if (parser) params.set("parser", parser);
  if (options?.limit !== undefined) params.set("limit", String(options.limit));
  if (options?.offset !== undefined) params.set("offset", String(options.offset));
  const response = await apiRequest(`/api/jobs?${params}`, { signal });
  const totalHeader = response.headers.get("X-Total-Count");
  const data = (await response.json()) as JobList;
  if (totalHeader !== null) {
    const parsed = Number.parseInt(totalHeader, 10);
    if (Number.isSafeInteger(parsed) && parsed >= 0) {
      jobListTotals.set(data, parsed);
    }
  }
  return data;
}

export type Readiness = { unavailable: string[] };

// /ready is public. Its 503 response is data, not a generic request error.
export async function getReadiness(signal?: AbortSignal): Promise<Readiness> {
  const controller = new AbortController();
  const abort = () => controller.abort(signal?.reason);
  if (signal?.aborted) abort();
  else signal?.addEventListener("abort", abort, { once: true });
  const timeout = setTimeout(
    () => controller.abort(new DOMException("Readiness request timed out", "TimeoutError")),
    10000,
  );
  try {
    const response = await fetch("/ready", { signal: controller.signal });
    const body: unknown = await response.json();
    if (
      response.ok &&
      typeof body === "object" &&
      body !== null &&
      "status" in body &&
      body.status === "ready"
    ) {
      return { unavailable: [] };
    }
    if (response.status === 503 && typeof body === "object" && body !== null && "detail" in body) {
      const detail = body.detail;
      if (
        typeof detail === "object" &&
        detail !== null &&
        "unavailable" in detail &&
        Array.isArray(detail.unavailable) &&
        detail.unavailable.every((check) => typeof check === "string")
      ) {
        return { unavailable: detail.unavailable };
      }
    }
    throw new Error("Readiness could not be read");
  } finally {
    clearTimeout(timeout);
    signal?.removeEventListener("abort", abort);
  }
}

export class ApiError extends Error {
  readonly status: number;
  // The API's error code, when the body is {"detail": {"code", "message"}}.
  readonly code: ErrorCode | undefined;

  constructor(status: number, code: ErrorCode | undefined, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

function isErrorDetail(value: unknown): value is Schemas["ErrorDetail"] {
  return (
    typeof value === "object" &&
    value !== null &&
    "code" in value &&
    "message" in value &&
    typeof value.code === "string" &&
    typeof value.message === "string"
  );
}

async function toApiError(response: Response): Promise<ApiError> {
  let body: unknown;
  try {
    body = await response.json();
  } catch {
    // Not JSON, e.g. a proxy error page.
    body = undefined;
  }
  const detail =
    typeof body === "object" && body !== null && "detail" in body ? body.detail : undefined;
  if (isErrorDetail(detail)) {
    return new ApiError(response.status, detail.code, detail.message);
  }
  return new ApiError(response.status, undefined, `Request failed with status ${response.status}`);
}

// The one place the UI calls the API. A network failure rejects with fetch's own TypeError,
// and an aborted request (init.signal) with a DOMException named AbortError.
export async function apiRequest(path: string, init?: RequestInit): Promise<Response> {
  // Read the key on every call, so a key entered or forgotten since the last call is used.
  const headers = new Headers(init?.headers);
  const apiKey = getApiKey();
  if (apiKey !== null) {
    headers.set(API_KEY_HEADER, apiKey);
  }
  const response = await fetch(path, { ...init, headers });
  // A 401 means the key we sent is wrong. If the key changed while the request was on its way,
  // the 401 is about the old key, so the new one stays.
  if (response.status === 401 && apiKey !== null && getApiKey() === apiKey) {
    clearApiKey("rejected");
  }
  if (!response.ok) {
    throw await toApiError(response);
  }
  return response;
}

export async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await apiRequest(path, init);
  return (await response.json()) as T;
}

// Without detail=full the API answers only the job ID, the status and the error of a failed
// job. detail=full adds the stored record.
export function getJob(
  jobId: string,
  signal: AbortSignal | undefined,
  detail: "full",
): Promise<JobStatusFullResponse>;
export function getJob(
  jobId: string,
  signal?: AbortSignal,
  detail?: "ets" | "full",
): Promise<JobStatusResponse>;
export function getJob(
  jobId: string,
  signal?: AbortSignal,
  detail?: "ets" | "full",
): Promise<JobStatusResponse> {
  const params = new URLSearchParams();
  if (detail !== undefined) params.set("detail", detail);
  const query = params.size > 0 ? `?${params}` : "";
  return apiFetch(`/api/jobs/${encodeURIComponent(jobId)}${query}`, { signal });
}

// Deletes a done, failed or cancelled job: the job row only, not the document, the PDF or the
// artifacts. 409 job_not_finished for a job in any other status, 404 for one that is already gone.
export async function deleteJob(jobId: string, signal?: AbortSignal): Promise<void> {
  await apiRequest(`/api/jobs/${encodeURIComponent(jobId)}`, { method: "DELETE", signal });
}

// Cancels a job that has not finished and returns the job as it is now, with the stored record,
// as getJob with detail=full does, so the body has the time the job ended. 409
// job_already_finished when the job is already done, failed or cancelled.
export function cancelJob(jobId: string, signal?: AbortSignal): Promise<CancelledJobFullResponse> {
  return apiFetch(`/api/jobs/${encodeURIComponent(jobId)}/cancel?detail=full`, {
    method: "POST",
    signal,
  });
}

// The ETS rows of a done job. 409 until the job is done; 500 artifact_invalid when the stored
// extraction artifact cannot be read.
export type JobEtsEditOp = Schemas["JobEtsEditOp"];

export function patchJobEtsEdits(
  jobId: string,
  edits: JobEtsEditOp[],
  signal?: AbortSignal,
): Promise<Schemas["PatchJobEtsEditsResponse"]> {
  return apiFetch(`/api/jobs/${encodeURIComponent(jobId)}/ets/edits`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ edits }),
    signal,
  });
}

// Best-effort save on tab close; errors are ignored because the page is unloading.
export function patchJobEtsEditsKeepalive(jobId: string, edits: JobEtsEditOp[]): void {
  const headers = new Headers({ "Content-Type": "application/json" });
  const apiKey = getApiKey();
  if (apiKey !== null) {
    headers.set(API_KEY_HEADER, apiKey);
  }
  void fetch(`/api/jobs/${encodeURIComponent(jobId)}/ets/edits`, {
    method: "PATCH",
    headers,
    body: JSON.stringify({ edits }),
    keepalive: true,
  }).catch(() => {
    // Ignore keepalive network errors during page unload.
  });
}

export function getJobEts(
  jobId: string,
  options?: { source?: boolean; signal?: AbortSignal },
): Promise<EtsRowsResponse> {
  const source = options?.source === true ? "?source=true" : "";
  return apiFetch(`/api/jobs/${encodeURIComponent(jobId)}/ets${source}`, {
    signal: options?.signal,
  });
}

// The largest PDF the API accepts (BIOPARSER_MAX_UPLOAD_BYTES), so the browser checks
// against the limit the API really runs with.
export function getUploadLimits(): Promise<UploadLimitsResponse> {
  return apiFetch("/api/upload-limits");
}

// Stores the PDF. The API answers 201 for a new document and 200 for one it already has;
// both return the checksum the job is started with.
export function uploadDocument(
  file: File,
  title?: string,
  signal?: AbortSignal,
): Promise<DocumentMetadataResponse> {
  const body = new FormData();
  body.append("file", file);
  if (title?.trim()) body.append("title", title);
  // No Content-Type header: the browser sets multipart/form-data with its boundary.
  return apiFetch("/api/documents", { method: "POST", body, signal });
}

export function startDocumentJob(
  checksum: string,
  request: CreateJobRequest,
  signal?: AbortSignal,
): Promise<AcceptedJobResponse> {
  return apiFetch(`/api/documents/${encodeURIComponent(checksum)}/jobs`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(request),
    signal,
  });
}

export function updateDocumentTitle(
  checksum: string,
  title: Schemas["UpdateDocumentRequest"]["title"],
  signal?: AbortSignal,
): Promise<DocumentMetadataResponse> {
  return apiFetch(`/api/documents/${encodeURIComponent(checksum)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title }),
    signal,
  });
}

// Every stored PDF, newest first.
export function listDocuments(
  signal?: AbortSignal,
  options?: { limit?: number; offset?: number },
): Promise<DocumentMetadataResponse[]> {
  const params = new URLSearchParams();
  if (options?.limit !== undefined) params.set("limit", String(options.limit));
  if (options?.offset !== undefined) params.set("offset", String(options.offset));
  const query = params.size > 0 ? `?${params}` : "";
  return apiFetch(`/api/documents${query}`, { signal });
}

// The parser artifact, from the job's `parsed` state on. 409 until then.
export function getParserArtifact(jobId: string, signal?: AbortSignal): Promise<ParserArtifact> {
  return apiFetch(`/api/jobs/${encodeURIComponent(jobId)}/artifacts/parser`, { signal });
}

// The extraction artifact of a `done` job. 409 until then.
export function getExtractionArtifact(
  jobId: string,
  signal?: AbortSignal,
): Promise<ExtractionArtifact> {
  return apiFetch(`/api/jobs/${encodeURIComponent(jobId)}/artifacts/extraction`, { signal });
}

// The stored PDF, as bytes: the route needs X-API-Key, so it cannot be a plain link.
export async function getDocumentFile(
  checksum: string,
  signal?: AbortSignal,
): Promise<ArrayBuffer> {
  const response = await apiRequest(`/api/documents/${encodeURIComponent(checksum)}/file`, {
    signal,
  });
  return response.arrayBuffer();
}
