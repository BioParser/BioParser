import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router";
import {
  ApiError,
  cancelJob,
  deleteJob,
  getJob,
  type JobList,
  type JobStatusFullResponse,
} from "../api/client";
import { EvidenceView } from "../evidence/EvidenceView";
import { type EvidenceField, parseEvidenceField } from "../evidence/fieldEvidence";
import { artifactQueryKey } from "../evidence/useEvidenceArtifacts";
import { jobQueryKey } from "../evidence/usePdfDocument";
import { isFinished, JOB_STATUS_LABELS, waitingFor } from "../jobStatus";
import { formatDuration, isoDuration, jobTimes } from "../jobTiming";
import { JobResults } from "../results/JobResults";
import { resultsQueryKey } from "../results/useJobResults";
import { EditDocumentTitle } from "./EditDocumentTitle";

const OBSERVATION_PARAM = "observation";

const STAGES = ["queued", "parsing", "parsed", "extracting", "done"] as const;
type FailedJob = Extract<JobStatusFullResponse, { status: "failed" }>;
type FailureCode = FailedJob["error"]["code"];
type FailedStage = FailedJob["failed_stage"];

const STAGE_WHEN: Record<FailedStage, string> = {
  queued: "while the job was queued",
  parsing: "while the PDF was being parsed",
  parsed: "while the job was waiting to be extracted",
  extracting: "while traits were being extracted",
};

function failureMessage(stage: FailedStage, code: FailureCode): string {
  if (code === "deferral_expired") {
    return `A service the job needs did not answer for an hour ${STAGE_WHEN[stage]}.`;
  }
  if (code === "retries_exhausted") {
    return `The job was tried until its attempt limit ${STAGE_WHEN[stage]}.`;
  }
  if (code === "timeout") {
    return `The job took too long ${STAGE_WHEN[stage]}.`;
  }
  if (code === "internal_error") {
    return `An unexpected error stopped the job ${STAGE_WHEN[stage]}.`;
  }
  if (code === "invalid_pdf") return "The file could not be read as a valid PDF.";
  if (code === "parse_failed") return "The PDF could not be parsed.";
  return "Traits could not be extracted from the parsed document.";
}

// Hours and minutes: a job fails after about an hour of waiting.
function waitTime(since: string): string {
  return new Date(since).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function isPermanentError(error: Error | null): boolean {
  return (
    error instanceof ApiError &&
    error.status >= 400 &&
    error.status < 500 &&
    error.status !== 408 &&
    error.status !== 429
  );
}

export function JobDetailPage() {
  const { jobId = "" } = useParams();
  const [searchParams, setSearchParams] = useSearchParams();
  const observationIndex = parseObservationIndex(searchParams.get(OBSERVATION_PARAM));
  const field = parseEvidenceField(searchParams.get("field"));
  // Each selection is a history entry: Back returns to the previous observation, then closes.
  function openEvidence(index: number, field?: EvidenceField) {
    setSearchParams((previous) => {
      const next = new URLSearchParams(previous);
      next.set(OBSERVATION_PARAM, String(index));
      if (field === undefined) next.delete("field");
      else next.set("field", field);
      return next;
    });
  }
  function closeEvidence() {
    setSearchParams((previous) => {
      const next = new URLSearchParams(previous);
      next.delete(OBSERVATION_PARAM);
      next.delete("field");
      return next;
    });
  }
  const showEvidence = observationIndex !== null;
  const [visible, setVisible] = useState(document.visibilityState !== "hidden");
  useEffect(() => {
    const update = () => setVisible(document.visibilityState !== "hidden");
    document.addEventListener("visibilitychange", update);
    return () => document.removeEventListener("visibilitychange", update);
  }, []);

  const job = useQuery({
    // detail=full: the page shows the stored record, and usePdfDocument reads the document
    // checksum from the same cache entry.
    queryKey: jobQueryKey(jobId),
    queryFn: ({ signal }) => getJob(jobId, signal, "full"),
    enabled: visible,
    // Polling is also the retry schedule, so transient failures remain visible.
    retry: false,
    refetchOnWindowFocus: false,
    refetchInterval: (query) => {
      if (!visible || isPermanentError(query.state.error)) return false;
      const status = query.state.data?.status;
      return status !== undefined && isFinished(status) ? false : 3000;
    },
  });
  const missing = job.error instanceof ApiError && [404, 422].includes(job.error.status);

  return (
    <div className={showEvidence ? "job-detail job-detail-with-evidence" : "job-detail"}>
      <div>
        <h1>Job</h1>
        <p className="job-id">
          Job ID: <code>{jobId}</code>
        </p>
        {job.isPending && <p role="status">Loading job…</p>}
        {job.error && (
          <p role="alert">
            {missing
              ? "There is no such job."
              : isPermanentError(job.error)
                ? "The job could not be loaded. Check your access and try again."
                : "The API is temporarily unavailable. Retrying automatically…"}
          </p>
        )}
        {!missing && job.data && (
          <JobStatus
            job={job.data}
            observationIndex={observationIndex}
            onSelectObservation={openEvidence}
          />
        )}
      </div>
      {showEvidence && (
        <EvidenceView
          jobId={jobId}
          observationIndex={observationIndex}
          field={field}
          onClose={closeEvidence}
        />
      )}
    </div>
  );
}

function JobStatus({
  job,
  observationIndex,
  onSelectObservation,
}: {
  job: JobStatusFullResponse;
  observationIndex: number | null;
  onSelectObservation: (index: number, field?: EvidenceField) => void;
}) {
  // A failed or cancelled job shows the stage it stopped at.
  const stopped =
    job.status === "failed"
      ? job.failed_stage
      : job.status === "cancelled"
        ? job.cancelled_stage
        : null;
  const stage =
    job.status === "failed"
      ? STAGES.indexOf(job.failed_stage)
      : job.status === "cancelled"
        ? STAGES.indexOf(job.cancelled_stage)
        : STAGES.indexOf(job.status);
  const ending = job.status === "failed" || job.status === "cancelled" ? job.status : null;
  const wait = waitingFor(job);
  // The job a cancel came too late for: it had already finished. Kept by id, so the note
  // does not follow the page to another job.
  const [finishedFirst, setFinishedFirst] = useState<string | null>(null);
  return (
    <>
      <section className="job-summary" aria-labelledby="job-details-heading">
        <h2 id="job-details-heading">{job.title || job.display_name || "Unnamed PDF"}</h2>
        {job.title && job.display_name && <p className="document-filename">{job.display_name}</p>}
        <EditDocumentTitle key={`title-${job.job_id}`} job={job} />
        <dl>
          <dt>Parser</dt>
          <dd>{job.parser}</dd>
          <dt>Extractor</dt>
          <dd>{job.extractor}</dd>
          <dt>Created</dt>
          <dd>
            <time dateTime={job.created_at}>{new Date(job.created_at).toLocaleString()}</time>
          </dd>
          <StageTimes job={job} />
        </dl>
        {isFinished(job.status) ? (
          // key: another job's page starts with the question closed and no delete of its own.
          <DeleteJob
            key={job.job_id}
            jobId={job.job_id}
            displayName={job.title || job.display_name}
          />
        ) : (
          <CancelJob key={job.job_id} jobId={job.job_id} onFinishedFirst={setFinishedFirst} />
        )}
      </section>
      <section aria-labelledby="job-progress-heading" className="card job-section">
        <h2 id="job-progress-heading">Progress</h2>
        <p role="status" className={`job-status-line status-badge status-${job.status}`}>
          Status: {job.status}
        </p>
        {finishedFirst === job.job_id && isFinished(job.status) && job.status !== "cancelled" && (
          <p className="job-cancel-late">
            The job finished before it could be cancelled, so it keeps its {job.status} status.
          </p>
        )}
        {job.status === "cancelled" && (
          <p className="job-cancelled">The job was cancelled {STAGE_WHEN[job.cancelled_stage]}.</p>
        )}
        {wait && (
          <p className="job-waiting">
            Waiting for {wait.service} since{" "}
            <time dateTime={wait.since}>{waitTime(wait.since)}</time>. The job fails if{" "}
            {wait.service} isn't able to start it within an hour.
          </p>
        )}
        <ol className="job-detail-progress" aria-label="Job progress">
          {STAGES.map((status, index) => (
            <li
              key={status}
              aria-current={index === stage ? "step" : undefined}
              className={
                index === stage && ending !== null
                  ? ending
                  : index === stage && job.status === "done"
                    ? "done"
                    : undefined
              }
            >
              {status === "parsed" && stopped === "parsed"
                ? "Waiting to extract"
                : JOB_STATUS_LABELS[status]}
              {index === stage && ending !== null ? ` — ${ending}` : ""}
              {/* The check mark shows it; screen readers hear it. */}
              {index < stage && <span className="visually-hidden"> — complete</span>}
            </li>
          ))}
        </ol>
      </section>
      {job.status === "failed" && (
        <div role="alert" className="job-failure">
          <p>
            Job failed: <code>{job.error.code}</code>
          </p>
          <p>{failureMessage(job.failed_stage, job.error.code)}</p>
        </div>
      )}
      {job.status === "done" && (
        <section aria-labelledby="job-results-heading" className="job-section">
          <h2 id="job-results-heading">Results</h2>
          {/* Keyed by job: the route keeps the page mounted when it moves to another job,
              and the expanded rows and the hide-flagged choice belong to one job. */}
          <JobResults
            key={job.job_id}
            jobId={job.job_id}
            displayName={job.display_name}
            selectedIndex={observationIndex}
            onSelect={onSelectObservation}
          />
        </section>
      )}
    </>
  );
}

// The time now, once a second while `ticking`, so a running job's time counts up.
function useNow(ticking: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!ticking) return;
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [ticking]);
  return now;
}

const ENDED: Record<string, string> = {
  failed: "until it failed",
  cancelled: "until it was cancelled",
};

function Duration({ ms }: { ms: number | null }) {
  // No time: the stage has not ended, or the job is older than its stage times.
  if (ms === null) return <>—</>;
  return <time dateTime={isoDuration(ms)}>{formatDuration(ms)}</time>;
}

// How long the parse and the extraction took, and the job in all: from its creation to its
// result. A retried stage counts only the attempt that succeeded.
function StageTimes({ job }: { job: JobStatusFullResponse }) {
  const now = useNow(!isFinished(job.status));
  const times = jobTimes(job, now);
  const ending = ENDED[job.status];
  return (
    <>
      <dt>Parse time</dt>
      <dd>
        <Duration ms={times.parse} />
      </dd>
      <dt>Extraction time</dt>
      <dd>
        <Duration ms={times.extraction} />
      </dd>
      <dt>Total time</dt>
      <dd>
        <Duration ms={times.total} />
        {times.total !== null && times.running && " so far"}
        {times.total !== null && ending && `, ${ending}`}
      </dd>
    </>
  );
}

// An unfinished job can be cancelled. Work that is already running is not stopped, but its
// result is not recorded.
function CancelJob({
  jobId,
  onFinishedFirst,
}: {
  jobId: string;
  onFinishedFirst: (jobId: string) => void;
}) {
  const queryClient = useQueryClient();
  const [confirming, setConfirming] = useState(false);
  const cancelButton = useRef<HTMLButtonElement>(null);
  const keepButton = useRef<HTMLButtonElement>(null);
  const opened = useRef(false);
  useEffect(() => {
    if (confirming) keepButton.current?.focus();
    else if (opened.current) cancelButton.current?.focus();
  }, [confirming]);

  // As with a delete, the id is the mutation's variable and the callbacks use it, not this
  // render's props: they also run after this component has gone.
  const cancel = useMutation({
    mutationFn: (id: string) => cancelJob(id),
    onSuccess: async (cancel, id) => {
      // The page polls the job. A read already in flight began before the cancel and would put
      // the earlier status back after the write below, so it is dropped first.
      await queryClient.cancelQueries({ queryKey: jobQueryKey(id), exact: true });
      // The response is the full job as the cancel left it, with the time it ended, so the
      // page shows it without loading it again.
      queryClient.setQueryData<JobStatusFullResponse>(jobQueryKey(id), cancel);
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

  if (!confirming) {
    return (
      <p className="job-cancel">
        <button
          type="button"
          ref={cancelButton}
          onClick={() => {
            opened.current = true;
            setConfirming(true);
          }}
        >
          Cancel job
        </button>
      </p>
    );
  }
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
            setConfirming(false);
          }}
        >
          Keep the job
        </button>
      </p>
    </div>
  );
}

// The dashboard shows this name once after a delete (see DashboardPage).
export type DeletedJobState = { deletedJob: string };

// A finished job can be deleted. The API keeps the document, the PDF and the artifacts.
function DeleteJob({ jobId, displayName }: { jobId: string; displayName: string | null }) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const [confirming, setConfirming] = useState(false);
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

  if (!confirming) {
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
      <p id="job-delete-question">
        Delete this job? It leaves the job lists. The PDF and its stored results are kept.
      </p>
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
            setConfirming(false);
          }}
        >
          Cancel
        </button>
      </p>
    </div>
  );
}

function parseObservationIndex(value: string | null): number | null {
  return value !== null && /^\d+$/.test(value) ? Number(value) : null;
}
