import { createHash, randomUUID } from "node:crypto";
import type { IncomingMessage, ServerResponse } from "node:http";
import type { Connect } from "vite";
import type { components } from "../src/api/schema.ts";
import {
  checksum as defaultChecksum,
  emptyEts,
  emptyExtraction,
  fullResults,
  parserArtifact,
  pdfBytes,
  rangeResults,
  showcaseResults,
  tableResults,
  textResults,
} from "./data.ts";
import { LONG_NAME, STORED_SUM, STORED_TITLE } from "./ids.ts";
import { INITIAL_JOBS, type JobJson, job, jobJson, type MockJob } from "./jobs.ts";

type Schemas = components["schemas"];
type JsonBody =
  | Schemas["ReadinessResponse"]
  | Schemas["UploadLimitsResponse"]
  | Schemas["DocumentMetadataResponse"]
  | Schemas["DocumentMetadataResponse"][]
  | Schemas["AcceptedJobResponse"]
  | Schemas["CancelledJobResponse"]
  | Schemas["ErrorResponse"]
  | Schemas["HTTPValidationError"]
  | Schemas["EtsRowsResponse"]
  | Schemas["ExtractionArtifact"]
  | Schemas["ParserArtifact"]
  | JobJson
  | JobJson[];

// A mock API for `npm run dev:mock` and for Playwright's `vite preview`. Adding an endpoint
// is one entry in ROUTES. Job routes share the fixture list, which DELETE can change.

const EDITABLE_COLUMN_LIST = [
  "verbatimTraitName",
  "scientificName",
  "verbatimScientificName",
  "verbatimTraitValue",
  "verbatimTraitUnit",
  "taxonRank",
  "sex",
  "lifeStage",
  "measurementMethod",
  "measurementRemarks",
  "measurementDeterminedBy",
  "statisticalMethod",
  "individualCount",
  "dispersion",
  "measurementValue_min",
  "measurementValue_max",
  "measurementAccuracy",
  "references",
  "verbatimLocality",
] as const;

type EditableColumn = (typeof EDITABLE_COLUMN_LIST)[number];
const EDITABLE_COLUMNS = new Set<string>(EDITABLE_COLUMN_LIST);

type StoredDocument = Schemas["DocumentMetadataResponse"];

type MockState = {
  jobs: MockJob[];
  documents: StoredDocument[];
  etsByJob: Map<string, Schemas["EtsRowsResponse"]>;
};

function createMockState(): MockState {
  return {
    jobs: structuredClone(INITIAL_JOBS),
    documents: [storedDocument()],
    etsByJob: new Map(),
  };
}

export const MOCK_RESET_PATH = "/_mock/reset";

type Ctx = {
  jobs: MockJob[];
  documents: StoredDocument[];
  etsByJob: Map<string, Schemas["EtsRowsResponse"]>;
  response: ServerResponse;
  request: IncomingMessage;
};

type Route = {
  method?: string;
  pattern: RegExp;
  handle: (ctx: Ctx, match: RegExpMatchArray) => void;
};

function send(response: ServerResponse, status: number, body: JsonBody) {
  response.statusCode = status;
  response.setHeader("content-type", "application/json");
  response.end(JSON.stringify(body));
}

function error(code: Schemas["ErrorDetail"]["code"], message: string): Schemas["ErrorResponse"] {
  return { detail: { code, message } };
}

function notReady(message: string) {
  return error("artifact_not_available", message);
}

function findJob(jobs: MockJob[], id: string) {
  const index = jobs.findIndex((item) => item.id === id);
  return { index, job: index >= 0 ? jobs[index] : undefined };
}

function jobRoute(
  pattern: RegExp,
  handle: (ctx: Ctx, job: MockJob, index: number) => void,
  method?: string,
): Route {
  return {
    method,
    pattern,
    handle: (ctx, match) => {
      const { index, job } = findJob(ctx.jobs, match[1] ?? "");
      if (job === undefined) {
        send(ctx.response, 404, error("job_not_found", "Job not found"));
        return;
      }
      handle(ctx, job, index);
    },
  };
}

const STORED_BYTES = Buffer.from("%PDF-1.7\n");

function storedDocument(): StoredDocument {
  const sum = createHash("sha256").update(STORED_BYTES).digest("hex");
  if (sum !== STORED_SUM) {
    throw new Error("stored PDF checksum drifted");
  }
  return {
    checksum: STORED_SUM,
    display_name: LONG_NAME,
    title: STORED_TITLE,
    upload_time: "2026-11-20T08:00:00Z",
    size_bytes: STORED_BYTES.length,
  };
}

function readBody(request: IncomingMessage): Promise<Buffer> {
  return new Promise((resolve, reject) => {
    const chunks: Buffer[] = [];
    request.on("data", (chunk) => chunks.push(Buffer.from(chunk)));
    request.on("end", () => resolve(Buffer.concat(chunks)));
    request.on("error", reject);
  });
}

function jsonBody(bytes: Buffer): unknown {
  return JSON.parse(bytes.toString() || "{}") as unknown;
}

function boundaryOf(contentType: string): string | undefined {
  const match = /boundary=(?:"([^"]+)"|([^;]+))/i.exec(contentType);
  return match?.[1] ?? match?.[2]?.trim();
}

function badJson(response: ServerResponse) {
  const body: Schemas["HTTPValidationError"] = {
    detail: [
      {
        loc: ["body"],
        msg: "The request body is not valid JSON.",
        type: "json_invalid",
      },
    ],
  };
  send(response, 400, body);
}

function invalidParser(response: ServerResponse, parser: string) {
  const body: Schemas["HTTPValidationError"] = {
    detail: [
      {
        loc: ["body", "parser"],
        msg: "Input should be 'mineru'",
        type: "literal_error",
        input: parser,
      },
    ],
  };
  send(response, 422, body);
}

function invalidExtractor(response: ServerResponse, extractor: string) {
  const body: Schemas["HTTPValidationError"] = {
    detail: [
      {
        loc: ["body", "extractor"],
        msg: "Input should be 'default'",
        type: "literal_error",
        input: extractor,
      },
    ],
  };
  send(response, 422, body);
}

function formParts(
  body: Buffer,
  boundary: string,
): { name: string; filename?: string; bytes: Buffer }[] {
  const sep = Buffer.from(`--${boundary}`);
  const parts: { name: string; filename?: string; bytes: Buffer }[] = [];
  let start = body.indexOf(sep);
  while (start >= 0) {
    start += sep.length;
    if (body.subarray(start, start + 2).toString() === "--") {
      break;
    }
    if (body.subarray(start, start + 2).toString() === "\r\n") {
      start += 2;
    }
    const next = body.indexOf(sep, start);
    if (next < 0) {
      break;
    }
    let chunk = body.subarray(start, next);
    if (chunk.subarray(-2).toString() === "\r\n") {
      chunk = chunk.subarray(0, -2);
    }
    const headerEnd = chunk.indexOf("\r\n\r\n");
    if (headerEnd >= 0) {
      const headers = chunk.subarray(0, headerEnd).toString();
      const name = /name="([^"]+)"/.exec(headers)?.[1];
      const filename = /filename="([^"]*)"/.exec(headers)?.[1];
      if (name !== undefined) {
        parts.push({ name, filename, bytes: chunk.subarray(headerEnd + 4) });
      }
    }
    start = next;
  }
  return parts;
}

const ROUTES: Route[] = [
  {
    method: "GET",
    pattern: /^\/ready$/,
    handle: ({ response }) => send(response, 200, { status: "ready" }),
  },
  {
    method: "GET",
    pattern: /^\/api\/jobs$/,
    handle: ({ jobs, response, request }) => {
      const url = new URL(request.url ?? "/", "http://localhost");
      const status = url.searchParams.get("status");
      const parser = url.searchParams.get("parser");
      const matched = jobs.filter(
        (item) =>
          (status === null || status === "" || item.status === status) &&
          (parser === null || parser === "" || item.parser === parser),
      );
      send(response, 200, matched.map(jobJson));
    },
  },
  {
    method: "GET",
    pattern: /^\/api\/upload-limits$/,
    handle: ({ response }) => send(response, 200, { max_upload_bytes: 20971520 }),
  },
  {
    method: "GET",
    pattern: /^\/api\/documents$/,
    handle: ({ documents, response }) => send(response, 200, documents),
  },
  {
    method: "POST",
    pattern: /^\/api\/documents$/,
    handle: ({ documents, response, request }) => {
      void readBody(request).then((body) => {
        const boundary = boundaryOf(request.headers["content-type"] ?? "");
        if (boundary === undefined) {
          send(response, 400, error("missing_file", "The upload has no file."));
          return;
        }
        const parts = formParts(body, boundary);
        const file = parts.find((part) => part.name === "file");
        const titlePart = parts.find((part) => part.name === "title");
        if (file === undefined) {
          send(response, 400, error("missing_file", "The upload has no file."));
          return;
        }
        const title = titlePart?.bytes.toString().trim() || null;
        const sum = createHash("sha256").update(file.bytes).digest("hex");
        const existing = documents.find((item) => item.checksum === sum);
        if (existing !== undefined) {
          if (title !== null) {
            existing.title = title;
          }
          send(response, 200, existing);
          return;
        }
        const created: StoredDocument = {
          checksum: sum,
          display_name: file.filename || "upload.pdf",
          title,
          upload_time: new Date().toISOString(),
          size_bytes: file.bytes.length,
        };
        documents.unshift(created);
        send(response, 201, created);
      });
    },
  },
  {
    method: "POST",
    pattern: /^\/api\/documents\/([^/]+)\/jobs$/,
    handle: ({ jobs, documents, response, request }, match) => {
      const document = documents.find((item) => item.checksum === match[1]);
      if (document === undefined) {
        send(response, 404, error("document_not_found", "There is no such document."));
        return;
      }
      void readBody(request).then((body) => {
        let parser: MockJob["parser"] = "mineru";
        try {
          const parsed = jsonBody(body) as { parser?: string; extractor?: string };
          if (parsed.extractor !== undefined && parsed.extractor !== "default") {
            invalidExtractor(response, parsed.extractor);
            return;
          }
          if (parsed.parser !== undefined && parsed.parser !== "mineru") {
            invalidParser(response, parsed.parser);
            return;
          }
          if (parsed.parser === "mineru") {
            parser = "mineru";
          }
        } catch {
          badJson(response);
          return;
        }
        const created = job(
          randomUUID(),
          document.display_name ?? "upload.pdf",
          new Date().toISOString(),
          {
            parser,
            documentChecksum: document.checksum,
          },
        );
        jobs.unshift(created);
        send(response, 202, { job_id: created.id, status: "queued" });
      });
    },
  },
  {
    method: "GET",
    pattern: /^\/api\/documents\/[^/]+\/file$/,
    handle: ({ response }) => {
      response.setHeader("content-type", "application/pdf");
      response.end(pdfBytes);
    },
  },
  jobRoute(
    /^\/api\/jobs\/([^/]+)$/,
    ({ jobs, response }, _job, index) => {
      jobs.splice(index, 1);
      response.statusCode = 204;
      response.end();
    },
    "DELETE",
  ),
  jobRoute(
    /^\/api\/jobs\/([^/]+)$/,
    ({ response }, item) => send(response, 200, jobJson(item)),
    "GET",
  ),
  jobRoute(
    /^\/api\/jobs\/([^/]+)\/cancel$/,
    ({ jobs, response }, item, index) => {
      if (item.status === "done" || item.status === "failed" || item.status === "cancelled") {
        send(
          response,
          409,
          error(
            "job_already_finished",
            "The job is already done, failed or cancelled, so it cannot be cancelled.",
          ),
        );
        return;
      }
      const cancelled = {
        ...item,
        status: "cancelled" as const,
        cancelledStage: item.status,
        finishedAt: new Date().toISOString(),
      };
      jobs[index] = cancelled;
      // The UI cancels with detail=full; the mock answers every job read with the full body.
      send(response, 200, jobJson(cancelled));
    },
    "POST",
  ),
  {
    method: "PATCH",
    pattern: /^\/api\/documents\/([^/]+)$/,
    handle: ({ jobs, documents, response, request }, match) => {
      void readBody(request).then((body) => {
        let parsed: { title?: string | null };
        try {
          parsed = jsonBody(body) as { title?: string | null };
        } catch {
          badJson(response);
          return;
        }
        const title = parsed.title?.trim() || null;
        for (const item of jobs) {
          if ((item.documentChecksum ?? defaultChecksum) === match[1]) {
            item.title = title;
          }
        }
        const document = documents.find((item) => item.checksum === match[1]);
        if (document !== undefined) {
          document.title = title;
        }
        send(response, 200, {
          checksum: match[1],
          title,
          display_name: document?.display_name ?? null,
          upload_time: document?.upload_time ?? new Date().toISOString(),
          size_bytes: document?.size_bytes ?? 0,
        });
      });
    },
  },
  jobRoute(
    /^\/api\/jobs\/([^/]+)\/artifacts\/parser$/,
    ({ response }, item) => {
      if (!item.parserArtifact) {
        send(response, 409, notReady("The job has no parser artifact yet."));
        return;
      }
      send(response, 200, parserArtifact);
    },
    "GET",
  ),
  jobRoute(
    /^\/api\/jobs\/([^/]+)\/ets$/,
    ({ etsByJob, response }, item) => sendResults(response, item, true, etsByJob),
    "GET",
  ),
  jobRoute(
    /^\/api\/jobs\/([^/]+)\/ets$/,
    ({ etsByJob, response, request }, item) => {
      if (item.status !== "done" || item.extraction === "none") {
        send(response, 409, notReady("The job has no results yet."));
        return;
      }
      void readBody(request)
        .then((body) => {
          let parsed: unknown;
          try {
            parsed = jsonBody(body);
          } catch {
            badJson(response);
            return;
          }
          const edits =
            typeof parsed === "object" && parsed !== null && "edits" in parsed
              ? (parsed as { edits?: unknown }).edits
              : undefined;
          if (!Array.isArray(edits) || edits.length === 0) {
            send(response, 422, error("invalid_ets_edit", "edits must be a non-empty array"));
            return;
          }
          const current = getMutableEts(item, etsByJob);
          for (const rawPatch of edits) {
            if (typeof rawPatch !== "object" || rawPatch === null || Array.isArray(rawPatch)) {
              send(response, 422, error("invalid_ets_edit", "each edit must be an object"));
              return;
            }
            const patch = rawPatch as { row_index?: unknown; fields?: unknown };
            if (
              typeof patch.row_index !== "number" ||
              !Number.isInteger(patch.row_index) ||
              patch.row_index < 0 ||
              patch.row_index >= current.rows.length
            ) {
              send(response, 422, error("invalid_ets_edit", "row_index is out of range"));
              return;
            }
            if (
              typeof patch.fields !== "object" ||
              patch.fields === null ||
              Array.isArray(patch.fields)
            ) {
              send(response, 422, error("invalid_ets_edit", "fields must be an object"));
              return;
            }
            const entries = Object.entries(patch.fields as Record<string, unknown>);
            if (entries.length === 0) {
              send(response, 422, error("invalid_ets_edit", "fields cannot be empty"));
              return;
            }
            const row = current.rows[patch.row_index];
            for (const [column, rawValue] of entries) {
              if (!EDITABLE_COLUMNS.has(column)) {
                send(
                  response,
                  422,
                  error("invalid_ets_edit", `Unknown editable column: ${column}`),
                );
                return;
              }
              if (rawValue !== null && typeof rawValue !== "string") {
                send(
                  response,
                  422,
                  error("invalid_ets_edit", `${column} must be a string or null`),
                );
                return;
              }
              const col = column as EditableColumn;
              const cleaned = rawValue === null || rawValue.trim() === "" ? null : rawValue;
              if (col === "verbatimTraitName") {
                if (cleaned === null) {
                  send(
                    response,
                    422,
                    error("invalid_ets_edit", "verbatimTraitName cannot be empty"),
                  );
                  return;
                }
                row[col] = cleaned;
              } else {
                if (col === "scientificName" && cleaned !== row.scientificName) {
                  row.taxonID = null;
                }
                row[col] = cleaned;
              }
            }
          }
          etsByJob.set(item.id, current);
          send(response, 200, current);
        })
        .catch(() => {
          if (!response.writableEnded) {
            send(response, 503, error("storage_unavailable", "Failed to read request body"));
          }
        });
    },
    "PATCH",
  ),
  jobRoute(
    /^\/api\/jobs\/([^/]+)\/artifacts\/extraction$/,
    ({ etsByJob, response }, item) => sendResults(response, item, false, etsByJob),
    "GET",
  ),
];

function baseEts(item: MockJob): Schemas["EtsRowsResponse"] {
  if (item.extraction === "empty") return emptyEts;
  if (item.extraction === "showcase") return showcaseResults.ets;
  if (item.extraction === "text") return textResults.ets;
  if (item.extraction === "ranges") return rangeResults.ets;
  if (item.extraction === "full") return fullResults.ets;
  return tableResults.ets;
}

function getMutableEts(
  item: MockJob,
  etsByJob: Map<string, Schemas["EtsRowsResponse"]>,
): Schemas["EtsRowsResponse"] {
  return structuredClone(etsByJob.get(item.id) ?? baseEts(item));
}

function sendResults(
  response: ServerResponse,
  item: MockJob,
  asEts: boolean,
  etsByJob: Map<string, Schemas["EtsRowsResponse"]>,
) {
  if (item.extraction === "none") {
    send(response, 409, notReady("The job has no results yet."));
    return;
  }
  if (asEts) {
    send(response, 200, etsByJob.get(item.id) ?? baseEts(item));
    return;
  }
  if (item.extraction === "empty") {
    send(response, 200, emptyExtraction);
    return;
  }
  let body = tableResults;
  if (item.extraction === "showcase") {
    body = showcaseResults;
  } else if (item.extraction === "text") {
    body = textResults;
  } else if (item.extraction === "ranges") {
    body = rangeResults;
  } else if (item.extraction === "full") {
    body = fullResults;
  }
  send(response, 200, body.extraction);
}

export function attachMock(middlewares: Connect.Server) {
  let state = createMockState();
  middlewares.use((request, response, next) => {
    const path = new URL(request.url ?? "/", "http://localhost").pathname;
    const method = (request.method ?? "GET").toUpperCase();
    if (path === MOCK_RESET_PATH && method === "POST") {
      state = createMockState();
      response.statusCode = 204;
      response.end();
      return;
    }
    if (path !== "/ready" && !path.startsWith("/api/")) return next();
    for (const route of ROUTES) {
      if (route.method !== undefined && route.method !== method) continue;
      const match = path.match(route.pattern);
      if (match === null) continue;
      route.handle(
        {
          jobs: state.jobs,
          documents: state.documents,
          etsByJob: state.etsByJob,
          response,
          request,
        },
        match,
      );
      return;
    }
    send(response, 404, error("job_not_found", "Not found"));
  });
}
