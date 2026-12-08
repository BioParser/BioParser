import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { Link, useLocation, useSearchParams } from "react-router";
import { ApiError, getReadiness, type JobList, type JobStatus, listJobs } from "../api/client";
import { shouldRetry } from "../api/queryClient";
import {
  isFinished,
  JOB_STATUS_LABELS,
  jobStatusLabel,
  WAITING_LABEL,
  waitingFor,
} from "../jobStatus";
import { formatDuration, isoDuration, jobTimes } from "../jobTiming";
import type { DeletedJobState } from "./JobDetailPage";

const INTERVAL = 5000;
const IDLE_INTERVAL = 30000;
const PAGE_SIZE = 10;
const STATUSES: JobStatus[] = [
  "queued",
  "parsing",
  "parsed",
  "extracting",
  "done",
  "failed",
  "cancelled",
];
// Not a stored status. The dashboard asks for every job and keeps the waiting ones.
const WAITING = "waiting";

function Progress({ job }: { job: JobList[number] }) {
  const parseCompleted =
    job.status === "parsed" ||
    job.status === "extracting" ||
    (job.status === "failed" &&
      (job.failed_stage === "parsed" || job.failed_stage === "extracting")) ||
    (job.status === "cancelled" &&
      (job.cancelled_stage === "parsed" || job.cancelled_stage === "extracting"));
  // Two steps: a done job has both complete, and the status beside them says Done.
  const completed = job.status === "done" ? 2 : parseCompleted ? 1 : 0;
  const active = job.status === "parsing" ? 0 : job.status === "extracting" ? 1 : -1;
  // The step a failed job stopped at. Only its bar's color says so: the status beside it
  // already says Failed.
  const failed = job.status === "failed" ? completed : -1;
  return (
    <ol className="job-progress" aria-label={`Progress: ${JOB_STATUS_LABELS[job.status]}`}>
      {["Parse", "Extract"].map((step, index) => (
        <li
          key={step}
          className={
            index < completed
              ? "complete"
              : index === active
                ? "active"
                : index === failed
                  ? "failed"
                  : ""
          }
        >
          {index < completed ? "✓ " : index === active ? "● " : "○ "}
          {step}
        </li>
      ))}
    </ol>
  );
}

// From upload to result, for a done job. The job's page times the other statuses.
function TotalTime({ job }: { job: JobList[number] }) {
  const total = job.status === "done" ? jobTimes(job, Date.now()).total : null;
  if (total === null) return <>—</>;
  return <time dateTime={isoDuration(total)}>{formatDuration(total)}</time>;
}

export function DashboardPage() {
  const [params, setParams] = useSearchParams();
  // Set by the job page after a delete.
  const deletedJob = (useLocation().state as Partial<DeletedJobState> | null)?.deletedJob;
  const status = params.get("status") ?? "";
  const waitingOnly = status === WAITING;
  const apiStatus = waitingOnly ? "" : status;
  const invalidStatus = apiStatus !== "" && !STATUSES.includes(apiStatus as JobStatus);
  const parser = params.get("parser") ?? "";
  const requestedPage = Number(params.get("page") ?? 1);
  const jobs = useQuery({
    queryKey: ["jobs", apiStatus, parser],
    queryFn: ({ signal }) => listJobs(apiStatus, parser, signal),
    enabled: !invalidStatus,
    retry: false,
    refetchOnWindowFocus: false,
    refetchInterval: (query) => {
      if (invalidStatus) return false;
      if (query.state.error) return shouldRetry(0, query.state.error) ? INTERVAL : false;
      return query.state.data?.some((job) => !isFinished(job.status)) ? INTERVAL : IDLE_INTERVAL;
    },
  });
  const readiness = useQuery({
    queryKey: ["readiness"],
    queryFn: ({ signal }) => getReadiness(signal),
    retry: false,
    refetchOnWindowFocus: false,
    refetchInterval: INTERVAL,
  });
  const all = jobs.data ?? [];
  const legacyParserOptions = useMemo(() => {
    const names = new Set<string>();
    for (const job of all) {
      if (job.parser && job.parser !== "mineru") {
        names.add(job.parser);
      }
    }
    return [...names].sort();
  }, [all]);
  const items = waitingOnly ? all.filter((job) => waitingFor(job) !== null) : all;
  const pageCount = Math.max(1, Math.ceil(items.length / PAGE_SIZE));
  const page = Math.min(
    pageCount,
    Number.isSafeInteger(requestedPage) && requestedPage > 0 ? requestedPage : 1,
  );
  function filter(name: string, value: string) {
    setParams((previous) => {
      const next = new URLSearchParams(previous);
      if (value) next.set(name, value);
      else next.delete(name);
      next.delete("page");
      return next;
    });
  }
  function turnPage(value: number) {
    setParams((previous) => {
      const next = new URLSearchParams(previous);
      next.set("page", String(value));
      return next;
    });
  }
  const unavailable = readiness.data?.unavailable ?? [];
  const unknown = readiness.isError || !readiness.data;
  const configurationError = unavailable.includes("config");
  const grafanaUrl = import.meta.env.VITE_GRAFANA_URL;
  const errorMessage =
    jobs.error instanceof ApiError && jobs.error.code === "job_state_unreadable"
      ? "The job list cannot be read."
      : jobs.error && !shouldRetry(0, jobs.error)
        ? "The job list request was refused. Check the filters and API access."
        : "The job list is temporarily unavailable. Retrying in a few seconds.";

  return (
    <>
      <div className="dashboard-heading">
        <div>
          <h1>Dashboard</h1>
          <p>Follow your document extraction jobs.</p>
          {deletedJob !== undefined && <p role="status">Deleted the job for {deletedJob}.</p>}
        </div>
        <Link className="dashboard-start" to="/jobs/new">
          Start a job
        </Link>
      </div>
      <div className="dashboard-grid">
        <section aria-labelledby="jobs-heading" className="dashboard-jobs">
          <h2 id="jobs-heading">Jobs</h2>
          <div className="dashboard-filters">
            <label>
              Status
              <select value={status} onChange={(event) => filter("status", event.target.value)}>
                <option value="">All statuses</option>
                <option value={WAITING}>{WAITING_LABEL}</option>
                {invalidStatus && <option value={status}>{status}</option>}
                {STATUSES.map((value) => (
                  <option key={value} value={value}>
                    {JOB_STATUS_LABELS[value]}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Parser
              <select value={parser} onChange={(event) => filter("parser", event.target.value)}>
                <option value="">All parsers</option>
                <option value="mineru">MinerU</option>
                {legacyParserOptions.map((value) => (
                  <option key={value} value={value}>
                    {value}
                  </option>
                ))}
                {parser && parser !== "mineru" && !legacyParserOptions.includes(parser) && (
                  <option value={parser}>{parser}</option>
                )}
              </select>
            </label>
          </div>
          {invalidStatus && (
            <p role="alert">Unknown status filter. Choose a status from the list.</p>
          )}
          {!invalidStatus && jobs.isPending && <p role="status">Loading jobs…</p>}
          {jobs.isError && (
            <div role="alert">
              <p>{errorMessage}</p>
              <button type="button" onClick={() => void jobs.refetch()}>
                Retry now
              </button>
            </div>
          )}
          {jobs.data && items.length === 0 && (
            <p className="empty-state">
              {status || parser ? (
                "No jobs match these filters."
              ) : (
                <>
                  There are no jobs yet. <Link to="/jobs/new">Start a job</Link>.
                </>
              )}
            </p>
          )}
          {items.length > 0 && (
            <>
              {/* Keyboard focus lets users scroll the table horizontally at narrow widths. */}
              {/* biome-ignore lint/a11y/noNoninteractiveTabindex: scroll regions need keyboard access */}
              <section className="jobs-scroll" aria-label="Job list" tabIndex={0}>
                <table className="jobs-table">
                  <caption>Jobs, newest first</caption>
                  <thead>
                    <tr>
                      {[
                        "File",
                        "Status",
                        "Progress",
                        "Parser",
                        "Extractor",
                        "Created",
                        "Total time",
                      ].map((heading) => (
                        <th key={heading} scope="col">
                          {heading}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {items.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE).map((job) => (
                      <tr key={job.job_id}>
                        <td>
                          <Link to={`/jobs/${encodeURIComponent(job.job_id)}`}>
                            {job.title || job.display_name || "Unnamed PDF"}
                          </Link>
                          {job.title && job.display_name && (
                            <small className="document-filename">{job.display_name}</small>
                          )}
                        </td>
                        <td>
                          {/* The error code is on the job's page, with what it means. So
                              are the service a waiting job waits for and since when. */}
                          <span
                            className={`job-status status-badge status-${waitingFor(job) ? "waiting" : job.status}`}
                          >
                            {jobStatusLabel(job)}
                          </span>
                        </td>
                        <td>
                          <Progress job={job} />
                        </td>
                        <td>{job.parser}</td>
                        <td>{job.extractor}</td>
                        <td>
                          <time dateTime={job.created_at}>
                            {new Date(job.created_at).toLocaleString()}
                          </time>
                        </td>
                        <td>
                          <TotalTime job={job} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </section>
              <nav aria-label="Job pages" className="job-pagination">
                <button type="button" disabled={page === 1} onClick={() => turnPage(page - 1)}>
                  Previous
                </button>
                <span aria-live="polite">
                  Page {page} of {pageCount} · {items.length} jobs
                </span>
                <button
                  type="button"
                  disabled={page === pageCount}
                  onClick={() => turnPage(page + 1)}
                >
                  Next
                </button>
              </nav>
            </>
          )}
        </section>
        <aside className="dashboard-services" aria-labelledby="services-heading">
          <h2 id="services-heading">Services</h2>
          <p className="services-note">Updates every 5 seconds while this tab is visible.</p>
          <dl>
            {[
              ["api", "API"],
              ["redis", "Redis"],
              ["postgres", "Postgres"],
              ["storage", "Artifact storage"],
            ].map(([key, name]) => {
              const state =
                key === "api"
                  ? readiness.isError
                    ? "Down"
                    : readiness.data
                      ? "Up"
                      : "Unknown"
                  : unknown || configurationError
                    ? "Unknown"
                    : unavailable.includes(key)
                      ? "Down"
                      : "Up";
              return (
                <div key={key}>
                  <dt>{name}</dt>
                  <dd className={`service-${state.toLowerCase()}`}>{state}</dd>
                </div>
              );
            })}
          </dl>
          {!unknown && configurationError && <p role="alert">Configuration error</p>}
          {grafanaUrl && (
            <a href={grafanaUrl} target="_blank" rel="noreferrer">
              Open Grafana ↗
            </a>
          )}
        </aside>
      </div>
    </>
  );
}
