import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ApiError, cancelJob, type JobStatusFullResponse } from "../api/client";
import { jobQueryKey, jobsKey } from "../api/keys";
import { cancelledJob } from "../jobStatus";
import { ConfirmDialog } from "./ConfirmDialog";

// An unfinished job can be cancelled. Work that is already running is not stopped, but its
// result is not used. The menu opens this on the question.
export function CancelDialog({
  jobId,
  onFinishedFirst,
  onClose,
}: {
  jobId: string;
  onFinishedFirst: (jobId: string) => void;
  onClose: () => void;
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
      void queryClient.invalidateQueries({ queryKey: jobsKey });
    },
    onError: (error, id) => {
      if (error instanceof ApiError && error.code === "job_already_finished") {
        onFinishedFirst(id);
        void queryClient.invalidateQueries({ queryKey: jobQueryKey(id), exact: true });
        void queryClient.invalidateQueries({ queryKey: jobsKey });
      }
    },
  });
  const finished =
    cancel.isError &&
    cancel.error instanceof ApiError &&
    cancel.error.code === "job_already_finished";

  return (
    <ConfirmDialog
      label="Cancel job"
      question="Cancel this job? It ends as cancelled. Work that is already running finishes in the background, and its result is not used."
      error={cancel.isError && !finished ? "The job could not be cancelled. Try again." : null}
      confirmLabel="Cancel job"
      pendingLabel="Cancelling…"
      onConfirm={() => cancel.mutate(jobId)}
      pending={cancel.isPending}
      dismissLabel="Keep the job"
      onDismiss={() => {
        cancel.reset();
        onClose();
      }}
      onClose={onClose}
    />
  );
}
