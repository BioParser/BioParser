import type { JobStatusFullResponse } from "../api/client";
import { JOB_STATUS_LABELS, waitingFor } from "../jobStatus";
import { STAGES } from "./access";
import { failureMessage } from "./failure";

function time(value: string): string {
  return new Date(value).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

const CANCELLED_WHEN = {
  queued: "while the job was queued",
  parsing: "while the PDF was being parsed",
  parsed: "while the job was waiting to be extracted",
  extracting: "while traits were being extracted",
} as const;

// Five segments. The words are for screen readers and the caption, so the bar can stay thin.
export function JobSteps({ job }: { job: JobStatusFullResponse }) {
  const failed = job.status === "failed";
  const cancelled = job.status === "cancelled";
  const stage = failed ? job.failed_stage : cancelled ? job.cancelled_stage : job.status;
  const at = STAGES.indexOf(stage as (typeof STAGES)[number]);
  const wait = cancelled ? null : waitingFor(job);
  return (
    <div className="insp-steps">
      <ol aria-label="Job progress">
        {STAGES.map((stage, index) => (
          <li
            key={stage}
            aria-current={index === at ? "step" : undefined}
            className={
              index < at
                ? "done"
                : index === at
                  ? failed
                    ? "failed"
                    : cancelled
                      ? "cancelled"
                      : wait
                        ? "waiting"
                        : "current"
                  : undefined
            }
          >
            <span className="visually-hidden">
              {JOB_STATUS_LABELS[stage]}
              {index < at ? ", complete" : ""}
              {index === at && failed ? ", failed" : ""}
              {index === at && cancelled ? ", cancelled" : ""}
            </span>
          </li>
        ))}
      </ol>
      {cancelled && (
        <p className="insp-steps-caption">
          The job was cancelled {CANCELLED_WHEN[job.cancelled_stage]}.
        </p>
      )}
      <p className="insp-steps-caption">
        {failed ? "Stopped at step " : cancelled ? "Stopped at step " : "Step "}
        {at + 1} of {STAGES.length}, {JOB_STATUS_LABELS[STAGES[at]]}.
        {wait && (
          <>
            {" "}
            Waiting for {wait.service} since {time(wait.since)}. The job fails if it can't start
            within an hour.
          </>
        )}
      </p>
      {failed && (
        <p role="alert" className="insp-steps-failure">
          {failureMessage(job.failed_stage, job.error.code)} <code>{job.error.code}</code>
        </p>
      )}
    </div>
  );
}
