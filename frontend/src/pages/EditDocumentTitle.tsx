import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useLayoutEffect, useRef, useState } from "react";
import { type JobList, type JobStatusFullResponse, updateDocumentTitle } from "../api/client";
import { jobKey, jobsKey } from "../api/keys";

// The title field stands in for the job's heading. The menu opens it, and it closes itself.
export function EditDocumentTitle({
  job,
  onClose,
}: {
  job: JobStatusFullResponse;
  onClose: (checksum?: string) => void;
}) {
  const queryClient = useQueryClient();
  const [title, setTitle] = useState(job.title || job.display_name || "");
  const input = useRef<HTMLInputElement>(null);
  const opener = useRef<HTMLElement | null>(null);
  useLayoutEffect(() => {
    opener.current = document.activeElement as HTMLElement | null;
    input.current?.focus();
    return () => opener.current?.focus();
  }, []);

  const saving = useMutation({
    mutationFn: ({ checksum, title }: { checksum: string; title: string | null }) =>
      updateDocumentTitle(checksum, title),
    onSuccess: async (document) => {
      // A poll started before the save must not put the old title back in the cache.
      await Promise.all([
        queryClient.cancelQueries({ queryKey: jobsKey }),
        queryClient.cancelQueries({
          queryKey: jobKey,
          predicate: (query) =>
            (query.state.data as JobStatusFullResponse | undefined)?.document_checksum ===
            document.checksum,
        }),
      ]);
      const update = (stored: JobStatusFullResponse) =>
        stored.document_checksum === document.checksum
          ? { ...stored, title: document.title ?? null }
          : stored;
      queryClient.setQueriesData<JobList>({ queryKey: jobsKey }, (jobs) => jobs?.map(update));
      queryClient.setQueriesData<JobStatusFullResponse>({ queryKey: jobKey }, (stored) =>
        stored ? update(stored) : stored,
      );
      // Refetch on returning to a dashboard, while showing the saved title immediately.
      void queryClient.invalidateQueries({ queryKey: jobsKey, refetchType: "none" });
    },
  });

  function cancel() {
    if (saving.isPending) return;
    saving.reset();
    onClose();
  }

  return (
    <div className="document-title-editor">
      <p id="document-title-help" className="visually-hidden">
        The title applies to every job of this PDF. Leave it blank to use the filename.
      </p>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (saving.isPending) return;
          const checksum = job.document_checksum;
          saving.mutate(
            { checksum, title: title.trim() ? title : null },
            { onSuccess: () => onClose(checksum) },
          );
        }}
        onKeyDown={(event) => {
          if (event.key === "Escape") {
            event.preventDefault();
            cancel();
          }
        }}
      >
        <label className="document-title-field">
          <span className="visually-hidden">Title</span>
          <input
            ref={input}
            type="text"
            value={title}
            maxLength={500}
            disabled={saving.isPending}
            aria-describedby="document-title-help"
            onChange={(event) => setTitle(event.currentTarget.value)}
          />
        </label>
        <button type="submit" disabled={saving.isPending}>
          {saving.isPending ? "Saving…" : "Save"}
        </button>
        <button type="button" disabled={saving.isPending} onClick={cancel}>
          Cancel
        </button>
      </form>
      {saving.isError && (
        <p className="document-title-error" role="alert">
          The title could not be saved. Try again.
        </p>
      )}
    </div>
  );
}
