// The same key the job page and the PDF loader share, so a loaded job is not fetched again.
export function jobQueryKey(jobId: string) {
  return ["job", jobId] as const;
}
