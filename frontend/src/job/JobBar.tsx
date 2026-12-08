import { useRef, useState } from "react";
import type { JobStatusFullResponse } from "../api/client";
import { isFinished, JOB_STATUS_LABELS, waitingFor } from "../jobStatus";
import { EditDocumentTitle } from "../pages/EditDocumentTitle";
import { inspectorAccess } from "./access";
import { CancelDialog } from "./CancelDialog";
import { DeleteDialog } from "./DeleteDialog";
import { DownloadIcon, DownloadMenu } from "./DownloadMenu";
import { JobSteps } from "./JobSteps";
import { JobTimesLine } from "./JobTimesLine";
import { Caret, Menu } from "./Menu";

// The top bar of the job page. The job's name and state, the page's actions, the job's facts,
// and a thin step bar while the job is still moving.

const FAILED_WHERE = {
  queued: "in the queue",
  parsing: "while parsing",
  parsed: "before extracting",
  extracting: "while extracting",
} as const;

function chipOf(job: JobStatusFullResponse): { label: string; className: string; busy: boolean } {
  if (job.status === "cancelled") {
    return { label: "Cancelled", className: "status-cancelled", busy: false };
  }
  if (job.status === "failed") {
    return {
      label: `Failed ${FAILED_WHERE[job.failed_stage]}`,
      className: "status-failed",
      busy: false,
    };
  }
  const wait = waitingFor(job);
  if (wait) {
    return { label: `Waiting for ${wait.service}`, className: "status-waiting", busy: false };
  }
  return {
    label: JOB_STATUS_LABELS[job.status],
    className: `status-${job.status}`,
    busy: job.status === "parsing" || job.status === "extracting",
  };
}

export function JobBar({
  job,
  jobId,
  error,
  inspectorOpen,
  onToggleInspector,
}: {
  job: JobStatusFullResponse | undefined;
  jobId: string;
  error: boolean;
  inspectorOpen: boolean;
  onToggleInspector: () => void;
}) {
  const access = inspectorAccess(job);
  const chip = job ? chipOf(job) : null;
  const moving = job !== undefined && job.status !== "done";
  const finished = job !== undefined && isFinished(job.status);
  const [cancelling, setCancelling] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [finishedFirst, setFinishedFirst] = useState<string | null>(null);
  const [editingFor, setEditingFor] = useState<string | null>(null);
  if (editingFor !== null && editingFor !== jobId) setEditingFor(null);
  const editingTitle = editingFor === jobId;
  const checksumNow = useRef(job?.document_checksum);
  checksumNow.current = job?.document_checksum;
  const name = job?.title || job?.display_name || "Job";
  return (
    <section
      className="job-summary insp-job"
      aria-labelledby={editingTitle ? undefined : "job-details-heading"}
      aria-label={editingTitle ? name : undefined}
    >
      <div className="insp-job-top">
        <div className="insp-job-name">
          {job && editingTitle ? (
            <EditDocumentTitle
              key={job.job_id}
              job={job}
              onClose={(checksum) =>
                setEditingFor((current) =>
                  checksum !== undefined && checksum !== checksumNow.current ? current : null,
                )
              }
            />
          ) : (
            <h2 id="job-details-heading" title={name}>
              {name}
            </h2>
          )}
          {job?.title && job.display_name && (
            <p className="document-filename">{job.display_name}</p>
          )}
          {chip && (
            <p
              role="status"
              className={`status-badge insp-chip ${chip.className}${chip.busy ? " insp-chip-busy" : ""}`}
            >
              {chip.label}
            </p>
          )}
        </div>
        <div className="insp-job-actions">
          {job?.status === "done" ? (
            <DownloadMenu jobId={jobId} displayName={job.display_name} />
          ) : (
            <button type="button" className="insp-menu-button" disabled>
              <DownloadIcon />
              Download
              <Caret />
            </button>
          )}
          <button
            type="button"
            className="insp-job-inspector"
            aria-pressed={access !== "none" && inspectorOpen}
            disabled={access === "none"}
            title={access === "none" ? "Available once the PDF is parsed" : undefined}
            onClick={onToggleInspector}
          >
            <InspectorIcon />
            Inspector
          </button>
          <Menu label="More actions" icon={<Dots />}>
            {(close) => (
              <>
                <button
                  type="button"
                  role="menuitem"
                  onClick={() => {
                    void navigator.clipboard?.writeText(jobId);
                    close();
                  }}
                >
                  Copy job ID
                </button>
                {job && (
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      close();
                      setEditingFor(jobId);
                    }}
                  >
                    Edit PDF title
                  </button>
                )}
                {job &&
                  (finished ? (
                    <button
                      type="button"
                      role="menuitem"
                      className="insp-menu-danger"
                      onClick={() => {
                        close();
                        setDeleting(true);
                      }}
                    >
                      Delete job
                    </button>
                  ) : (
                    <button
                      type="button"
                      role="menuitem"
                      className="insp-menu-danger"
                      onClick={() => {
                        close();
                        setCancelling(true);
                      }}
                    >
                      Cancel job
                    </button>
                  ))}
              </>
            )}
          </Menu>
        </div>
      </div>
      {error && <p role="alert">The job could not be loaded.</p>}
      {job && finishedFirst === jobId && finished && job.status !== "cancelled" && (
        <p className="job-cancel-late">
          The job finished before it could be cancelled, so it keeps its {job.status} status.
        </p>
      )}
      {job && (
        <p className="insp-job-meta">
          <span>
            <span className="insp-job-key">Parser</span> {job.parser}
          </span>
          <span>
            <span className="insp-job-key">Extractor</span> {job.extractor}
          </span>
          <span>
            <span className="insp-job-key">Created</span>{" "}
            <time dateTime={job.created_at}>{new Date(job.created_at).toLocaleString()}</time>
          </span>
        </p>
      )}
      {job && <JobTimesLine job={job} />}
      {job && moving && <JobSteps job={job} />}
      {job && cancelling && !finished && (
        <CancelDialog
          jobId={jobId}
          onFinishedFirst={setFinishedFirst}
          onClose={() => setCancelling(false)}
        />
      )}
      {job && deleting && (
        <DeleteDialog
          jobId={jobId}
          displayName={job.title ?? job.display_name}
          onClose={() => setDeleting(false)}
        />
      )}
    </section>
  );
}

function InspectorIcon() {
  return (
    <svg className="results-expand-icon" viewBox="0 0 16 16" aria-hidden="true">
      <rect x="1.75" y="2.25" width="12.5" height="11.5" rx="1.25" />
      <path d="M10 2.25v11.5" />
    </svg>
  );
}

function Dots() {
  return (
    <svg className="insp-dots" viewBox="0 0 16 16" aria-hidden="true">
      <circle cx="3" cy="8" r="1.4" />
      <circle cx="8" cy="8" r="1.4" />
      <circle cx="13" cy="8" r="1.4" />
    </svg>
  );
}
