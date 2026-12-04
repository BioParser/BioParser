import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router";
import { artifactQueryKey } from "../api/artifacts";
import { ApiError, deleteJob, type JobList } from "../api/client";
import { resultsQueryKey } from "../results/useJobResults";
import { jobQueryKey } from "./query";

// The dashboard shows this name once after a delete (see DashboardPage).
export type DeletedJobState = { deletedJob: string };

// A finished job can be deleted. The API keeps the document, the PDF and the artifacts.
export function DeleteJob({
  jobId,
  displayName,
  confirmOnly = false,
  onCancel,
}: {
  jobId: string;
  displayName: string | null;
  // Opens on the question, with no button of its own. A menu item or a dialog starts it.
  confirmOnly?: boolean;
  onCancel?: () => void;
}) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const [confirming, setConfirming] = useState(confirmOnly);
  const deleteButton = useRef<HTMLButtonElement>(null);
  const cancelButton = useRef<HTMLButtonElement>(null);
  const opened = useRef(false);
  useEffect(() => {
    if (confirming) cancelButton.current?.focus();
    else if (opened.current) deleteButton.current?.focus();
  }, [confirming]);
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
  // here run for that id even if the page has moved on; React Query hands a pending mutation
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
      queryClient.setQueriesData<JobList>({ queryKey: ["jobs"] }, (jobs) =>
        jobs?.filter((listed) => listed.job_id !== id),
      );
      void queryClient.invalidateQueries({ queryKey: ["jobs"] });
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

  if (!confirming && !confirmOnly) {
    return (
      <p className="job-delete">
        <button
          type="button"
          ref={deleteButton}
          onClick={() => {
            opened.current = true;
            setConfirming(true);
          }}
        >
          Delete job
        </button>
      </p>
    );
  }
  return (
    <div className="job-delete-confirm">
      <p id="job-delete-question">Delete this job? It leaves the job lists.</p>
      {removal.isError && (
        <p role="alert">
          {removal.error instanceof ApiError && removal.error.code === "job_not_finished"
            ? "Only a done, failed or cancelled job can be deleted."
            : "The job could not be deleted. Try again."}
        </p>
      )}
      <p className="job-delete-actions">
        <button
          type="button"
          className="button-danger"
          aria-describedby="job-delete-question"
          disabled={removal.isPending}
          onClick={confirmDelete}
        >
          {removal.isPending ? "Deleting…" : "Delete job"}
        </button>
        <button
          type="button"
          ref={cancelButton}
          aria-describedby="job-delete-question"
          disabled={removal.isPending}
          onClick={() => {
            removal.reset();
            if (confirmOnly) onCancel?.();
            else setConfirming(false);
          }}
        >
          Cancel
        </button>
      </p>
    </div>
  );
}
