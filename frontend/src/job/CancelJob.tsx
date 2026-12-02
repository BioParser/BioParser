import { useMutation, useQueryClient } from "@tanstack/react-query";
import { type RefObject, useLayoutEffect, useRef } from "react";
import { ApiError, cancelJob, type JobStatusFullResponse } from "../api/client";
import { cancelledJob } from "../jobStatus";
import { jobQueryKey } from "./query";

// The menu has handed the focus back to its button by now. Return there afterwards.
export function CancelDialog({
  jobId,
  onFinishedFirst,
  onClose,
}: {
  jobId: string;
  onFinishedFirst: (jobId: string) => void;
  onClose: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const keepButton = useRef<HTMLButtonElement>(null);
  useLayoutEffect(() => {
    const element = dialog.current;
    const opener = document.activeElement as HTMLElement | null;
    if (element && !element.open) element.showModal();
    // A closed dialog will not take the focus, and this runs after the dialog is open.
    keepButton.current?.focus();
    return () => {
      element?.close();
      opener?.focus();
    };
  }, []);
  return (
    <dialog ref={dialog} className="insp-dialog" aria-label="Cancel job" onCancel={onClose}>
      <CancelJob
        jobId={jobId}
        onFinishedFirst={onFinishedFirst}
        onClose={onClose}
        keepButton={keepButton}
      />
    </dialog>
  );
}

// An unfinished job can be cancelled. Work that is already running is not stopped, but its
// result is not used. The menu opens this on the question.
function CancelJob({
  jobId,
  onFinishedFirst,
  onClose,
  keepButton,
}: {
  jobId: string;
  onFinishedFirst: (jobId: string) => void;
  onClose: () => void;
  keepButton: RefObject<HTMLButtonElement | null>;
}) {
  const queryClient = useQueryClient();

  // As with a delete, the id is the mutation's variable and the callbacks use it, not this
  // render's props: they also run after this component has gone.
  const cancel = useMutation({
    mutationFn: (id: string) => cancelJob(id),
    onSuccess: async (result, id) => {
      // The page polls the job. A read already in flight began before the cancel and would put
      // the earlier status back after the write below, so it is dropped first.
      await queryClient.cancelQueries({ queryKey: jobQueryKey(id), exact: true });
      // The response is the short job. The record does not change on a cancel, so the page
      // applies the response to the job it has and shows it without a reload. With no job in
      // the cache, it loads the job again.
      const job = queryClient.getQueryData<JobStatusFullResponse>(jobQueryKey(id));
      if (job) queryClient.setQueryData(jobQueryKey(id), cancelledJob(job, result));
      else void queryClient.invalidateQueries({ queryKey: jobQueryKey(id), exact: true });
      void queryClient.invalidateQueries({ queryKey: ["jobs"] });
    },
    onError: (error, id) => {
      if (error instanceof ApiError && error.code === "job_already_finished") {
        onFinishedFirst(id);
        void queryClient.invalidateQueries({ queryKey: jobQueryKey(id), exact: true });
        void queryClient.invalidateQueries({ queryKey: ["jobs"] });
      }
    },
  });

  return (
    <div className="job-cancel-confirm">
      <p id="job-cancel-question">
        Cancel this job? It ends as cancelled. Work that is already running finishes in the
        background, and its result is not used.
      </p>
      {cancel.isError &&
        !(cancel.error instanceof ApiError && cancel.error.code === "job_already_finished") && (
          <p role="alert">The job could not be cancelled. Try again.</p>
        )}
      <p className="job-cancel-actions">
        <button
          type="button"
          className="button-danger"
          aria-describedby="job-cancel-question"
          disabled={cancel.isPending}
          onClick={() => cancel.mutate(jobId)}
        >
          {cancel.isPending ? "Cancelling…" : "Cancel job"}
        </button>
        <button
          type="button"
          ref={keepButton}
          aria-describedby="job-cancel-question"
          disabled={cancel.isPending}
          onClick={() => {
            cancel.reset();
            onClose();
          }}
        >
          Keep the job
        </button>
      </p>
    </div>
  );
}
