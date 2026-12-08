import type { JobStatusFullResponse } from "./api/client";
import { isFinished } from "./jobStatus";

// The stage times a full job carries. Each is null until the job reaches it, and on jobs
// created before the API recorded them.
type StageTimes = Pick<
  JobStatusFullResponse,
  | "created_at"
  | "status"
  | "parsing_started_at"
  | "parsed_at"
  | "extracting_started_at"
  | "finished_at"
>;

export interface JobTimes {
  // The attempt that succeeded: a retried stage restarts its time.
  parse: number | null;
  extraction: number | null;
  // From the job's creation to its result, or to now while it runs.
  total: number | null;
  // True while the job runs, so the total is the time so far.
  running: boolean;
}

function between(start: string | null | undefined, end: string | null | undefined) {
  if (!start || !end) return null;
  const ms = Date.parse(end) - Date.parse(start);
  // A clock that moved backwards gives no time rather than a negative one.
  return Number.isFinite(ms) && ms >= 0 ? ms : null;
}

// How long each stage took, in milliseconds. `now` times a job that has not finished.
export function jobTimes(job: StageTimes, now: number): JobTimes {
  const running = !isFinished(job.status);
  return {
    parse: between(job.parsing_started_at, job.parsed_at),
    extraction: job.status === "done" ? between(job.extracting_started_at, job.finished_at) : null,
    total: running
      ? between(job.created_at, new Date(now).toISOString())
      : between(job.created_at, job.finished_at),
    running,
  };
}

// "45 s", "2 min 14 s", "1 h 5 min", "2 d 3 h". The two largest units, rounded down.
export function formatDuration(ms: number): string {
  const seconds = Math.floor(ms / 1000);
  if (seconds < 1) return "under 1 s";
  const units: [number, string][] = [
    [Math.floor(seconds / 86400), "d"],
    [Math.floor(seconds / 3600) % 24, "h"],
    [Math.floor(seconds / 60) % 60, "min"],
    [seconds % 60, "s"],
  ];
  const first = units.findIndex(([value]) => value > 0);
  return units
    .slice(first, first + 2)
    .filter(([value]) => value > 0)
    .map(([value, unit]) => `${value} ${unit}`)
    .join(" ");
}

// The same duration as an HTML duration string, for a <time> element's dateTime.
export function isoDuration(ms: number): string {
  return `PT${Math.floor(ms / 1000)}S`;
}
