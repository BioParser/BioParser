// Every job detail. Invalidating this prefix covers each job id.
export const jobKey = ["job"] as const;

// The job page and the PDF loader share this key, so a loaded job is not fetched again.
export function jobQueryKey(jobId: string) {
  return [...jobKey, jobId] as const;
}

// Every dashboard list. Invalidating this prefix covers each status and parser filter.
export const jobsKey = ["jobs"] as const;

export function jobsQueryKey(status: string, parser: string) {
  return [...jobsKey, status, parser] as const;
}

export function readinessQueryKey() {
  return ["readiness"] as const;
}

// Not under ["jobs", ...]: invalidating the job list must not fetch artifacts of several MB again.
export function artifactQueryKey(kind: "parser" | "extraction", jobId: string) {
  return ["artifacts", kind, jobId] as const;
}

// Not under ["job", ...] or ["jobs", ...]: the job poll and the dashboard must not load the
// rows again. A done job's rows never change, because its extraction artifact never changes.
export function resultsQueryKey(jobId: string) {
  return ["results", jobId] as const;
}

export function pdfQueryKey(checksum: string) {
  return ["documents", checksum, "pdf"] as const;
}
