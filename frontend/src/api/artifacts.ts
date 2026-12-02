import { ApiError } from "./client";
import { shouldRetry } from "./queryClient";

// Not under ["jobs", ...]: invalidating the job list must not fetch artifacts of several MB again.
export function artifactQueryKey(kind: "parser" | "extraction", jobId: string) {
  return ["artifacts", kind, jobId] as const;
}

// A stored artifact the API cannot read (500 artifact_invalid) is read the same way next time.
export function retryArtifact(failureCount: number, error: Error): boolean {
  if (error instanceof ApiError && error.code === "artifact_invalid") {
    return false;
  }
  return shouldRetry(failureCount, error);
}
