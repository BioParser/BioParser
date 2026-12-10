import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { useNavigate } from "react-router";
import { ApiError, deleteJob, type JobList } from "../api/client";
import { artifactQueryKey, jobQueryKey, jobsKey, resultsQueryKey } from "../api/keys";
import { ConfirmDialog } from "./ConfirmDialog";

// The dashboard shows this name once after a delete (see DashboardPage).
export type DeletedJobState = { deletedJob: string };

// A finished job can be deleted. The API keeps the document, the PDF and the artifacts.
export function DeleteDialog({
  jobId,
  displayName,
  onClose,
}: {
  jobId: string;
  displayName: string | null;
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  // The job's cached data goes once the page has unmounted: removed while the page still
  // shows it, a query would load again at the next render.
  const deleted = useRef(false);
  useEffect(
    () => () => {
      if (!deleted.current) return;
      for (const queryKey of [
        jobQueryKey(jobId),
        resultsQueryKey(jobId),
        artifactQueryKey("parser", jobId),
        artifactQueryKey("extraction", jobId),
      ]) {
        queryClient.removeQueries({ queryKey, exact: true });
      }
    },
    [jobId, queryClient],
  );

  // The id to delete is the mutation's variable, fixed when the user confirms. The callbacks
  // here run for that id even if the page has moved on. React Query hands a pending mutation
  // the options of the latest render, so they must not read this render's props.
  const removal = useMutation({
    mutationFn: async (id: string) => {
      try {
        await deleteJob(id);
      } catch (error) {
        // Already deleted, for example in another tab: the outcome is the same.
        if (!(error instanceof ApiError && error.status === 404)) throw error;
      }
    },
    onSuccess: (_data, id) => {
      queryClient.setQueriesData<JobList>({ queryKey: jobsKey }, (jobs) =>
        jobs?.filter((listed) => listed.job_id !== id),
      );
      void queryClient.invalidateQueries({ queryKey: jobsKey });
    },
  });
  function confirmDelete() {
    const state: DeletedJobState = { deletedJob: displayName ?? "Unnamed PDF" };
    removal.mutate(jobId, {
      // Runs only while this job's page is still open: a delete that ends after the user has
      // gone elsewhere does not take them back to the dashboard.
      onSuccess: async () => {
        deleted.current = true;
        // replace: Back does not return to the page of a job that is gone.
        await navigate("/", { replace: true, state });
      },
    });
  }
  const error = !removal.isError
    ? null
    : removal.error instanceof ApiError && removal.error.code === "job_not_finished"
      ? "Only a done, failed or cancelled job can be deleted."
      : "The job could not be deleted. Try again.";

  return (
    <ConfirmDialog
      label="Delete job"
      question="Delete this job? It leaves the job lists."
      error={error}
      confirmLabel="Delete job"
      pendingLabel="Deleting…"
      onConfirm={confirmDelete}
      pending={removal.isPending}
      dismissLabel="Cancel"
      onDismiss={() => {
        removal.reset();
        onClose();
      }}
      onClose={onClose}
    />
  );
}
