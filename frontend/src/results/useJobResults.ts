import { useQuery } from "@tanstack/react-query";
import { getJobEts } from "../api/client";
import { resultsQueryKey } from "../api/keys";
import { retryArtifact } from "../api/queryClient";

export function useJobResults(jobId: string) {
  return useQuery({
    queryKey: resultsQueryKey(jobId),
    queryFn: ({ signal }) => getJobEts(jobId, { signal }),
    staleTime: Number.POSITIVE_INFINITY,
    refetchOnWindowFocus: true,
    // 503 and network errors are tried again; artifact_invalid and other 4xx are final.
    retry: retryArtifact,
  });
}
