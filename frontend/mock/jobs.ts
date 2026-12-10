import type { components } from "../src/api/schema";
import { checksum } from "./data";
import { IDS } from "./ids";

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
  extraction: "tables" | "text" | "showcase" | "full" | "ranges" | "empty" | "none";
  documentChecksum?: string;
  createdAt: string;
  failedStage?: "queued" | "parsing" | "parsed" | "extracting";
  waitingFor?: "parser" | "extractor";
  waitingSince?: string;
  title?: string | null;
  cancelledStage?: "queued" | "parsing" | "parsed" | "extracting";
  // Stage times, as the API records them. Unset is null, as on a job older than them.
  parsingStartedAt?: string;
  parsedAt?: string;
  extractingStartedAt?: string;
  finishedAt?: string;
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

function atOffset(createdAt: string, seconds: number) {
  return new Date(Date.parse(createdAt) + seconds * 1000).toISOString().replace(".000Z", "Z");
}

// The stage times of a job that ran to the end: offsets in seconds from its creation.
function ran(createdAt: string, parse: number, wait: number, extraction: number) {
  const at = (seconds: number) => atOffset(createdAt, seconds);
  return {
    parsingStartedAt: at(5),
    parsedAt: at(5 + parse),
    extractingStartedAt: at(5 + parse + wait),
    finishedAt: at(5 + parse + wait + extraction),
  };
}

// Failed in queue: only finished_at is set.
function failedInQueue(createdAt: string, delay = 3) {
  return { finishedAt: atOffset(createdAt, delay) };
}

// Failed during parsing: started parsing, never reached parsed_at.
function failedDuringParse(createdAt: string, elapsed = 45) {
  const at = (seconds: number) => atOffset(createdAt, seconds);
  return { parsingStartedAt: at(5), finishedAt: at(5 + elapsed) };
}

// Parse succeeded, then failed before extraction started.
function failedBeforeExtract(createdAt: string, parse: number, afterParse = 12) {
  const at = (seconds: number) => atOffset(createdAt, seconds);
  return {
    parsingStartedAt: at(5),
    parsedAt: at(5 + parse),
    finishedAt: at(5 + parse + afterParse),
  };
}

// Newest first. Done jobs sit further back so the dashboard's first page is the live and failed ones.
export const INITIAL_JOBS: MockJob[] = [
  job(IDS.queued, "queued.pdf", "2026-12-04T19:00:00Z"),
  job(IDS.queuedSecond, "queued, second upload.pdf", "2026-12-04T18:58:00Z"),
  job(IDS.waitingParser, "waiting for parser.pdf", "2026-12-04T18:50:00Z", {
    waitingFor: "parser",
    waitingSince: "2026-12-04T18:50:00Z",
  }),
  job(IDS.parsing, "parsing.pdf", "2026-12-04T18:35:00Z", {
    status: "parsing",
    parsingStartedAt: "2026-12-04T18:35:08Z",
  }),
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
    parsingStartedAt: "2026-12-04T17:55:10Z",
    parsedAt: "2026-12-04T17:56:45Z",
    extractingStartedAt: "2026-12-04T17:56:50Z",
  }),
  job(IDS.failedQueued, "failed in queue.pdf", "2026-12-04T17:30:00Z", {
    status: "failed",
    failedStage: "queued",
    ...failedInQueue("2026-12-04T17:30:00Z"),
  }),
  job(IDS.failedParsing, "failed while parsing.pdf", "2026-12-04T17:10:00Z", {
    status: "failed",
    failedStage: "parsing",
    ...failedDuringParse("2026-12-04T17:10:00Z", 52),
  }),
  job(IDS.failedParsed, "failed before extracting.pdf", "2026-12-04T16:50:00Z", {
    status: "failed",
    failedStage: "parsed",
    ...parsed,
    ...failedBeforeExtract("2026-12-04T16:50:00Z", 88, 15),
  }),
  job(IDS.failedExtracting, "failed while extracting, parse ready.pdf", "2026-12-04T16:25:00Z", {
    status: "failed",
    failedStage: "extracting",
    ...parsed,
    ...ran("2026-12-04T16:25:00Z", 90, 5, 400),
  }),
  job(IDS.noObservations, "done, no observations.pdf", "2026-12-04T16:00:00Z", {
    ...done,
    ...ran("2026-12-04T16:00:00Z", 40, 2, 15),
    extraction: "empty",
  }),
  job(IDS.done, "done, table cells, with citation.pdf", "2026-12-04T15:40:00Z", {
    ...done,
    ...ran("2026-12-04T15:40:00Z", 95, 3, 140),
    extraction: "tables",
  }),
  job(IDS.doneTables, "done, table cells, showcase.pdf", "2026-12-04T15:20:00Z", {
    ...done,
    ...ran("2026-12-04T15:20:00Z", 130, 4, 210),
    extraction: "showcase",
  }),
  job(IDS.doneSecond, "done, observations, no citation.pdf", "2026-12-04T15:00:00Z", {
    ...done,
    ...ran("2026-12-04T15:00:00Z", 70, 2, 95),
    extraction: "text",
  }),
  job(IDS.doneRanges, "done, range bounds, no citation.pdf", "2026-12-04T14:50:00Z", {
    ...done,
    ...ran("2026-12-04T14:50:00Z", 80, 3, 110),
    extraction: "ranges",
  }),
  job(IDS.doneFull, "done, full results.pdf", "2026-12-04T14:40:00Z", {
    ...done,
    ...ran("2026-12-04T14:40:00Z", 260, 75, 1330),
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
    parsing_started_at: item.parsingStartedAt ?? null,
    parsed_at: item.parsedAt ?? null,
    extracting_started_at: item.extractingStartedAt ?? null,
    finished_at: item.finishedAt ?? null,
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
