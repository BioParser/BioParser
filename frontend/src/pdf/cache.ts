import type { QueryClient, QueryKey } from "@tanstack/react-query";
import type { PDFDocumentProxy } from "pdfjs-dist";

export function pdfQueryKey(checksum: string) {
  return ["documents", checksum, "pdf"] as const;
}

function isPdfQueryKey(key: QueryKey): boolean {
  return key.length === 3 && key[0] === "documents" && key[2] === "pdf";
}

// pdf.js starts a worker for each opened document, and only destroying its loading task ends
// it. React Query removes a PDF after its gcTime, or at once when the API key is forgotten.
export function destroyPdfsOnRemove(queryClient: QueryClient): () => void {
  return queryClient.getQueryCache().subscribe((event) => {
    if (event.type !== "removed" || !isPdfQueryKey(event.query.queryKey)) {
      return;
    }
    const pdf = event.query.state.data as PDFDocumentProxy | undefined;
    void pdf?.loadingTask.destroy();
  });
}
