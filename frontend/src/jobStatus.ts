import type {
  CancelledJobFullResponse,
  CancelledJobResponse,
  JobStatus,
  JobStatusFullResponse,
} from "./api/client";

export const JOB_STATUS_LABELS: Record<JobStatus, string> = {
  queued: "Queued",
  parsing: "Parsing",
  parsed: "Parsed",
  extracting: "Extracting",
  done: "Done",
  failed: "Failed",
  cancelled: "Cancelled",
};

// Nothing follows these statuses, so a page stops polling a job that has one.
export const FINAL_STATUSES: readonly JobStatus[] = ["done", "failed", "cancelled"];

export function isFinished(status: JobStatus): boolean {
  return FINAL_STATUSES.includes(status);
}

type WaitingJob = Extract<JobStatusFullResponse, { waiting_for: unknown }>;
export type WaitingService = NonNullable<WaitingJob["waiting_for"]>;

// The service a deferred job waits for. The parse worker checks only MinerU, and the
// extract worker checks the vLLM server that runs the extraction model.
export const WAITING_SERVICE_NAMES: Record<WaitingService, string> = {
  parser: "MinerU",
  extractor: "the extraction model",
};

// What the job is waiting for, or null when it is not waiting.
export function waitingFor(job: JobStatusFullResponse): { service: string; since: string } | null {
  if (!("waiting_for" in job) || !job.waiting_for || !job.waiting_since) return null;
  return { service: WAITING_SERVICE_NAMES[job.waiting_for], since: job.waiting_since };
}

// The status shown in a job list. A waiting job says only Waiting: its page names the
// service and since when, and the progress column still shows its stage.
export function jobStatusLabel(job: JobStatusFullResponse): string {
  return waitingFor(job) ? WAITING_LABEL : JOB_STATUS_LABELS[job.status];
}

export const WAITING_LABEL = "Waiting";

// The job a page has, as a cancel left it. A cancel changes only the status, the stage and
// finished_at, so the stored record stays, and the wait and anything else of the old status go.
export function cancelledJob(
  job: JobStatusFullResponse,
  cancel: CancelledJobResponse,
): CancelledJobFullResponse {
  return {
    job_id: cancel.job_id,
    status: cancel.status,
    cancelled_stage: cancel.cancelled_stage,
    created_at: job.created_at,
    display_name: job.display_name,
    title: job.title,
    parser: job.parser,
    extractor: job.extractor,
    document_checksum: job.document_checksum,
    // A cancel ends the job, but its short response has no time. The page shows the job
    // as cancelled with the times it had, and a reload shows when it ended.
    parsing_started_at: job.parsing_started_at,
    parsed_at: job.parsed_at,
    extracting_started_at: job.extracting_started_at,
    finished_at: null,
  };
}
