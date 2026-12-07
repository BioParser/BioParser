import type { components } from "../src/api/schema.ts";
import { checksum } from "./data.ts";
import { IDS } from "./ids.ts";

type Schemas = components["schemas"];

// The dashboard and the job page both ask for detail=full.
export type JobJson =
  | Schemas["JobFullResponse"]
  | Schemas["FailedJobFullResponse"]
  | Schemas["CancelledJobFullResponse"];

// One fixture job per state the UI can show. Names are lowercase and name the state.

export type MockJob = {
  id: string;
  name: string;
  status: "queued" | "parsing" | "parsed" | "extracting" | "done" | "failed" | "cancelled";
  parser: "default" | "mineru";
  parserArtifact: boolean;
  extraction: "tables" | "text" | "showcase" | "full" | "empty" | "none";
  documentChecksum?: string;
  createdAt: string;
  failedStage?: "queued" | "parsing" | "parsed" | "extracting";
  waitingFor?: "parser" | "extractor";
  waitingSince?: string;
  title?: string | null;
  cancelledStage?: "queued" | "parsing" | "parsed" | "extracting";
};

// Defaults are a queued job with nothing stored yet. Pass only what differs.
export function job(
  id: string,
  name: string,
  createdAt: string,
  patch: Partial<MockJob> = {},
): MockJob {
  return {
    id,
    name,
    status: "queued",
    parser: "mineru",
    parserArtifact: false,
    extraction: "none",
    createdAt,
    ...patch,
  };
}

const parsed = { parserArtifact: true };
const done = { status: "done" as const, parserArtifact: true };

// Newest first. Done jobs sit further back so the dashboard's first page is the live and failed ones.
export const INITIAL_JOBS: MockJob[] = [
  job(IDS.queued, "queued.pdf", "2026-12-04T19:00:00Z"),
  job(IDS.queuedSecond, "queued, second upload.pdf", "2026-12-04T18:58:00Z"),
  job(IDS.waitingParser, "waiting for parser.pdf", "2026-12-04T18:50:00Z", {
    waitingFor: "parser",
    waitingSince: "2026-12-04T18:50:00Z",
  }),
  job(IDS.parsing, "parsing.pdf", "2026-12-04T18:35:00Z", { status: "parsing" }),
  job(IDS.parsed, "parsed.pdf", "2026-12-04T18:20:00Z", { status: "parsed", ...parsed }),
  job(IDS.waitingExtractor, "waiting for extractor.pdf", "2026-12-04T18:10:00Z", {
    status: "parsed",
    ...parsed,
    waitingFor: "extractor",
    waitingSince: "2026-12-04T18:10:00Z",
  }),
  job(IDS.extracting, "extracting, parse ready.pdf", "2026-12-04T17:55:00Z", {
    status: "extracting",
    ...parsed,
  }),
  job(IDS.failedQueued, "failed in queue.pdf", "2026-12-04T17:30:00Z", {
    status: "failed",
    failedStage: "queued",
  }),
  job(IDS.failedParsing, "failed while parsing.pdf", "2026-12-04T17:10:00Z", {
    status: "failed",
    failedStage: "parsing",
  }),
  job(IDS.failedParsed, "failed before extracting.pdf", "2026-12-04T16:50:00Z", {
    status: "failed",
    failedStage: "parsed",
    ...parsed,
  }),
  job(IDS.failedExtracting, "failed while extracting, parse ready.pdf", "2026-12-04T16:25:00Z", {
    status: "failed",
    failedStage: "extracting",
    ...parsed,
  }),
  job(IDS.noObservations, "done, no observations.pdf", "2026-12-04T16:00:00Z", {
    ...done,
    extraction: "empty",
  }),
  job(IDS.done, "done, table cells.pdf", "2026-12-04T15:40:00Z", {
    ...done,
    extraction: "tables",
  }),
  job(IDS.doneTables, "done, table cells, showcase.pdf", "2026-12-04T15:20:00Z", {
    ...done,
    extraction: "showcase",
  }),
  job(IDS.doneSecond, "done, observations.pdf", "2026-12-04T15:00:00Z", {
    ...done,
    extraction: "text",
  }),
  job(IDS.doneFull, "done, full results.pdf", "2026-12-04T14:40:00Z", {
    ...done,
    extraction: "full",
  }),
];

export function jobJson(item: MockJob): JobJson {
  const record = {
    job_id: item.id,
    display_name: item.name,
    parser: item.parser,
    extractor: "default",
    created_at: item.createdAt,
    document_checksum: item.documentChecksum ?? checksum,
    title: item.title ?? null,
  };
  if (item.status === "failed") {
    return {
      ...record,
      status: "failed",
      failed_stage: item.failedStage ?? "extracting",
      error: { code: "timeout" },
    };
  }
  if (item.status === "cancelled") {
    return {
      ...record,
      status: "cancelled",
      cancelled_stage: item.cancelledStage ?? "queued",
    };
  }
  return {
    ...record,
    status: item.status,
    waiting_for: item.waitingFor ?? null,
    waiting_since: item.waitingSince ?? null,
  };
}
