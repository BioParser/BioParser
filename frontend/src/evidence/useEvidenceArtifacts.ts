import { useQuery } from "@tanstack/react-query";
import {
  ApiError,
  type ExtractionArtifact,
  getExtractionArtifact,
  getParserArtifact,
  type ParserArtifact,
} from "../api/client";
import { shouldRetry } from "../api/queryClient";
import { indexTextBlocks, type Observation } from "./quotation";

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

function observationsOf(artifact: ExtractionArtifact): Observation[] {
  return artifact.observations ?? [];
}

function parserEvidence(artifact: ParserArtifact) {
  return {
    blocks: indexTextBlocks(artifact),
    problems: artifact.problems ?? [],
  };
}

// Both artifacts share the job's immutable cache. Expanded fields may already have loaded
// the extraction; the parser waits for this view. Each query fails independently.
export function useEvidenceArtifacts(jobId: string, enabled: boolean) {
  const parser = useQuery({
    queryKey: artifactQueryKey("parser", jobId),
    queryFn: ({ signal }) => getParserArtifact(jobId, signal),
    select: parserEvidence,
    staleTime: Number.POSITIVE_INFINITY,
    retry: retryArtifact,
    enabled,
  });
  const observations = useObservations(jobId, enabled);
  return { parser, observations };
}

// Expanded result fields need the extraction only; the parser and PDF stay lazy.
export function useObservations(jobId: string, enabled: boolean) {
  return useQuery({
    queryKey: artifactQueryKey("extraction", jobId),
    queryFn: ({ signal }) => getExtractionArtifact(jobId, signal),
    select: observationsOf,
    staleTime: Number.POSITIVE_INFINITY,
    retry: retryArtifact,
    enabled,
  });
}
