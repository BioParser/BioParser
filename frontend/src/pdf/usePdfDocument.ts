import { skipToken, useQuery } from "@tanstack/react-query";
import { retryArtifact } from "../api/artifacts";
import { ApiError, getDocumentFile, getJob, type JobStatusResponse } from "../api/client";
import { jobQueryKey } from "../job/query";
import { pdfQueryKey } from "./cache";

function documentChecksumOf(job: JobStatusResponse): string {
  if (!("document_checksum" in job)) {
    throw new Error("The job has no document checksum.");
  }
  return job.document_checksum;
}

// pdf.js refusing the bytes (not a PDF, damaged) happens again on every try. A failed request
// follows the artifact rule: retried unless the API cannot read the stored file.
export function retryDocument(failureCount: number, error: Error): boolean {
  if (!(error instanceof ApiError) && !(error instanceof TypeError)) {
    return false;
  }
  return retryArtifact(failureCount, error);
}

// The job's PDF, opened with pdf.js. It is fetched and opened once per document.
// Nothing loads while `enabled` is false.
export function usePdfDocument(jobId: string, enabled: boolean) {
  const checksum = useQuery({
    queryKey: jobQueryKey(jobId),
    queryFn: ({ signal }) => getJob(jobId, signal, "full"),
    select: documentChecksumOf,
    // The checksum never changes; the job page polls the status on its own.
    staleTime: Number.POSITIVE_INFINITY,
    enabled,
  });
  const documentChecksum = checksum.data;
  const pdf = useQuery({
    queryKey: pdfQueryKey(documentChecksum ?? ""),
    queryFn:
      documentChecksum === undefined
        ? skipToken
        : async ({ signal }) => {
            const bytes = await getDocumentFile(documentChecksum, signal);
            const { openPdf } = await import("./pdfjs");
            const document = await openPdf(bytes);
            // A query cancelled while pdf.js was opening drops the result, so the
            // removal above never sees this document: end its worker here.
            if (signal.aborted) {
              void document.loadingTask.destroy();
              signal.throwIfAborted();
            }
            return document;
          },
    staleTime: Number.POSITIVE_INFINITY,
    // A PDFDocumentProxy is a live object, not data to compare.
    structuralSharing: false,
    retry: retryDocument,
  });
  return { checksum, pdf };
}
