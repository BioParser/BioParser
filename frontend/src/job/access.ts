import type { JobStatusFullResponse } from "../api/client";

export const STAGES = ["queued", "parsing", "parsed", "extracting", "done"] as const;

// How much of the inspector a job can use. Parse needs the parsed pages. Evidence needs the
// extracted traits as well.
export type InspectorAccess = "none" | "parse" | "full";

export function inspectorAccess(job: JobStatusFullResponse | undefined): InspectorAccess {
  if (job === undefined) return "none";
  if (job.status === "failed") {
    return job.failed_stage === "parsed" || job.failed_stage === "extracting" ? "parse" : "none";
  }
  if (job.status === "cancelled") {
    return job.cancelled_stage === "parsed" || job.cancelled_stage === "extracting"
      ? "parse"
      : "none";
  }
  if (job.status === "done") return "full";
  return STAGES.indexOf(job.status) >= STAGES.indexOf("parsed") ? "parse" : "none";
}
