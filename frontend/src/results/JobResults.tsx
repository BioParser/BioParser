import { useQuery } from "@tanstack/react-query";
import { useLayoutEffect, useRef, useState } from "react";
import { getExtractionArtifact } from "../api/client";
import { artifactQueryKey } from "../api/keys";
import { retryArtifact } from "../api/queryClient";
import { ResultsTable, resultsError, rowCount } from "./ResultsTable";
import { useJobResults } from "./useJobResults";
import { flagsRow, parseWarnings } from "./warnings";

type JobResultsProps = {
  jobId: string;
  // The observation whose evidence is open, from 0, or null.
  selectedIndex: number | null;
  onSelect: (observationIndex: number) => void;
  // A click on an expanded field, when the evidence viewer can show it.
  onField?: (observationIndex: number, column: string) => void;
  // Whether the inspector is open. The job bar owns the button and the downloads.
  inspectorOpen?: boolean;
};

// A done job's observations: one table row per ETS row, the warnings of each. Downloads live
// in the job bar.
export function JobResults({
  jobId,
  selectedIndex,
  onSelect,
  onField,
  inspectorOpen = false,
}: JobResultsProps) {
  const results = useJobResults(jobId);
  const extraction = useQuery({
    queryKey: artifactQueryKey("extraction", jobId),
    queryFn: ({ signal }) => getExtractionArtifact(jobId, signal),
    staleTime: Number.POSITIVE_INFINITY,
    retry: retryArtifact,
    enabled: inspectorOpen,
  });
  const resultsRef = useRef<HTMLDivElement>(null);
  const [hideFlagged, setHideFlagged] = useState(false);
  // The observations whose fields are listed. Kept here, so hiding flagged rows and showing
  // them again does not close them.
  const [expanded, setExpanded] = useState<ReadonlySet<number>>(new Set());
  // Open the selected row when the selection changes. A later collapse stays collapsed.
  const [openedSelection, setOpenedSelection] = useState<number | null>(null);
  if (selectedIndex !== openedSelection) {
    setOpenedSelection(selectedIndex);
    if (selectedIndex !== null) {
      setExpanded((open) => {
        if (open.has(selectedIndex)) {
          return open;
        }
        const next = new Set(open);
        next.add(selectedIndex);
        return next;
      });
    }
  }
  function toggleFields(observationIndex: number) {
    setExpanded((open) => {
      const next = new Set(open);
      if (!next.delete(observationIndex)) {
        next.add(observationIndex);
      }
      return next;
    });
  }

  // Every open list uses the widest label among them, so the values share one left edge.
  // biome-ignore lint/correctness/useExhaustiveDependencies: rerun after the open lists or the rows change.
  useLayoutEffect(() => {
    const root = resultsRef.current;
    if (!root) {
      return;
    }
    root.style.setProperty("--field-label", "max-content");
    const labels = root.querySelectorAll<HTMLElement>(".results-field dt, .results-field-name");
    let max = 0;
    for (const label of labels) {
      max = Math.max(max, label.getBoundingClientRect().width);
    }
    if (max > 0) {
      root.style.setProperty("--field-label", `${Math.ceil(max)}px`);
    }
  }, [expanded, hideFlagged, results.data]);

  if (results.isPending) {
    return (
      <p role="status">
        {results.failureCount > 0
          ? "The results are temporarily unavailable. Retrying…"
          : "Loading results…"}
      </p>
    );
  }
  if (results.isError) {
    const { message, canRetry } = resultsError(results.error);
    return (
      <div role="alert" className="results-error">
        <p>{message}</p>
        {canRetry && (
          <button type="button" onClick={() => void results.refetch()}>
            Try again
          </button>
        )}
      </div>
    );
  }

  const body = results.data;
  // The position in the response is the observation's index in the extraction artifact:
  // the API returns the rows in observation order. It stays the same when rows are hidden.
  const entries = body.rows.map((row, index) => {
    const codes = parseWarnings(row.warnings);
    return { row, index, codes, flagged: codes.some(flagsRow) };
  });
  const flaggedCount = entries.filter((entry) => entry.flagged).length;
  const shown = hideFlagged ? entries.filter((entry) => !entry.flagged) : entries;
  const allOpen = shown.length > 0 && shown.every((entry) => expanded.has(entry.index));
  function setAllOpen(open: boolean) {
    setExpanded((current) => {
      const next = new Set(current);
      for (const entry of shown) {
        if (open) next.add(entry.index);
        else next.delete(entry.index);
      }
      return next;
    });
  }

  return (
    <div className="results" ref={resultsRef}>
      {entries.length === 0 ? (
        <p className="empty-state">No observations were found in this document.</p>
      ) : (
        <>
          <div className="results-toolbar">
            <label>
              <input
                type="checkbox"
                checked={hideFlagged}
                onChange={(event) => setHideFlagged(event.target.checked)}
              />{" "}
              Hide rows with warnings
            </label>
            <p role="status" className="results-count">
              {hideFlagged
                ? `${rowCount(flaggedCount)} hidden. Showing ${shown.length} of ${entries.length}.`
                : `${rowCount(flaggedCount)} of ${entries.length} flagged.`}
            </p>
            {shown.length > 0 && (
              <div className="results-toolbar-actions">
                <button
                  type="button"
                  className="results-expand-all"
                  onClick={() => setAllOpen(!allOpen)}
                >
                  <ExpandAllIcon collapse={allOpen} />
                  {allOpen ? "Collapse all" : "Open all"}
                </button>
              </div>
            )}
          </div>
          {shown.length === 0 ? (
            <p>Every observation has a warning. Clear “Hide rows with warnings” to see them.</p>
          ) : (
            <ResultsTable
              entries={shown}
              selectedIndex={selectedIndex}
              onSelect={onSelect}
              onField={onField}
              inspectorOpen={inspectorOpen}
              observations={extraction.data?.observations}
              expanded={expanded}
              onToggleFields={toggleFields}
            />
          )}
        </>
      )}
    </div>
  );
}

function ExpandAllIcon({ collapse }: { collapse: boolean }) {
  return (
    <svg className="results-expand-icon" viewBox="0 0 16 16" aria-hidden="true">
      {collapse ? (
        <>
          <path d="M3.25 7.25 8 2.5l4.75 4.75" />
          <path d="M3.25 12.25 8 7.5l4.75 4.75" />
        </>
      ) : (
        <>
          <path d="M3.25 3.75 8 8.5l4.75-4.75" />
          <path d="M3.25 8.75 8 13.5l4.75-4.75" />
        </>
      )}
    </svg>
  );
}
