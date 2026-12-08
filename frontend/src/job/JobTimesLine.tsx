import { useEffect, useState } from "react";
import type { JobStatusFullResponse } from "../api/client";
import { isFinished } from "../jobStatus";
import { formatDuration, isoDuration, jobTimes } from "../jobTiming";

const ENDED: Record<string, string> = {
  failed: "until it failed",
  cancelled: "until it was cancelled",
};

function useNow(ticking: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!ticking) {
      return;
    }
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [ticking]);
  return now;
}

function Duration({ ms }: { ms: number | null }) {
  if (ms === null) {
    return <>—</>;
  }
  return <time dateTime={isoDuration(ms)}>{formatDuration(ms)}</time>;
}

// Parse, extraction and total under the parser line. Total counts up while the job runs.
export function JobTimesLine({ job }: { job: JobStatusFullResponse }) {
  const now = useNow(!isFinished(job.status));
  const times = jobTimes(job, now);
  const ending = ENDED[job.status];
  return (
    <p className="insp-job-meta insp-job-times">
      <span>
        <span className="insp-job-key">Parse</span> <Duration ms={times.parse} />
      </span>
      <span>
        <span className="insp-job-key">Extraction</span> <Duration ms={times.extraction} />
      </span>
      <span>
        <span className="insp-job-key">Total</span> <Duration ms={times.total} />
        {times.total !== null && times.running && " so far"}
        {times.total !== null && ending && `, ${ending}`}
      </span>
    </p>
  );
}
