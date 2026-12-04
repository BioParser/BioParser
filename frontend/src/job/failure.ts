import type { JobStatusFullResponse } from "../api/client";

type FailedJob = Extract<JobStatusFullResponse, { status: "failed" }>;
type FailureCode = FailedJob["error"]["code"];
type FailedStage = FailedJob["failed_stage"];

const STAGE_WHEN: Record<FailedStage, string> = {
  queued: "while the job was queued",
  parsing: "while the PDF was being parsed",
  parsed: "while the job was waiting to be extracted",
  extracting: "while traits were being extracted",
};

export function stageWhen(stage: FailedStage): string {
  return STAGE_WHEN[stage];
}

export function failureMessage(stage: FailedStage, code: FailureCode): string {
  if (code === "deferral_expired") {
    return `A service the job needs did not answer for an hour ${stageWhen(stage)}.`;
  }
  if (code === "retries_exhausted") {
    return `The job was tried until its attempt limit ${stageWhen(stage)}.`;
  }
  if (code === "timeout") {
    return `The job took too long ${stageWhen(stage)}.`;
  }
  if (code === "internal_error") {
    return `An unexpected error stopped the job ${stageWhen(stage)}.`;
  }
  if (code === "invalid_pdf") return "The file could not be read as a valid PDF.";
  if (code === "parse_failed") return "The PDF could not be parsed.";
  return "Traits could not be extracted from the parsed document.";
}
