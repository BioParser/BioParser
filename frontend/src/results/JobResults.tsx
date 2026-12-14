import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  type EtsRow,
  getExtractionArtifact,
  getJobEts,
  patchJobEtsEdits,
  patchJobEtsEditsKeepalive,
} from "../api/client";
import { artifactQueryKey, resultsQueryKey } from "../api/keys";
import { retryArtifact } from "../api/queryClient";
import type { components } from "../api/schema";
import {
  buildEtsEditOps,
  draftFromRow,
  type RowEditDraft,
  syncDraftAfterSave,
} from "./etsEditDraft";
import { etsEditSaveErrorMessage } from "./etsEditSaveError";
import type { FieldListEditProps } from "./FieldList";
import { rowFields } from "./fields";
import { ResultsDatasetMeta } from "./ResultsDatasetMeta";
import { ResultsTable, resultsError, rowCount } from "./ResultsTable";
import { PenIcon } from "./RowEditIcons";
import { useJobResults } from "./useJobResults";
import { usePageHideFlush } from "./usePageHideFlush";
import { flagsRow, parseWarnings } from "./warnings";

type EtsRowsResponse = components["schemas"]["EtsRowsResponse"];

// Browser fetch keepalive bodies are capped around 64 KiB; warn on beforeunload above 60 KiB
// or above MAX_PATCH_ETS_EDITS (1000) ops.
const SAFE_KEEPALIVE_BYTES = 60_000;
const MAX_PATCH_ETS_EDITS = 1000;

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
  const queryClient = useQueryClient();
  const [tableEditMode, setTableEditMode] = useState(false);
  const [rowDrafts, setRowDrafts] = useState<Record<number, RowEditDraft>>({});
  const [savingRowIndex, setSavingRowIndex] = useState<number | null>(null);
  const [rowEditErrors, setRowEditErrors] = useState<Record<number, string>>({});
  const [batchEditError, setBatchEditError] = useState<string | null>(null);
  const [enterEditError, setEnterEditError] = useState<string | null>(null);
  const rowDraftsRef = useRef(rowDrafts);
  rowDraftsRef.current = rowDrafts;
  const extractorRowsRef = useRef<EtsRow[] | null>(null);
  const [enteringEditMode, setEnteringEditMode] = useState(false);
  const enterEditAbortRef = useRef<AbortController | null>(null);
  const saveInFlightRef = useRef(false);
  const pendingSaveRowsRef = useRef<Set<number>>(new Set());

  // biome-ignore lint/correctness/useExhaustiveDependencies: abort & clear pending queue whenever jobId changes or on unmount.
  useEffect(() => {
    return () => {
      enterEditAbortRef.current?.abort();
      enterEditAbortRef.current = null;
      pendingSaveRowsRef.current.clear();
      saveInFlightRef.current = false;
    };
  }, [jobId]);
  type SaveEditsPayload = {
    ops: Parameters<typeof patchJobEtsEdits>[1];
    /** Row index for per-row blur save; omit for Stop editing batch save. */
    errorScope?: number;
  };

  const saveEdits = useMutation({
    mutationFn: ({ ops }: SaveEditsPayload) => patchJobEtsEdits(jobId, ops),
    onSuccess: async (_, { errorScope }) => {
      await queryClient.refetchQueries({ queryKey: resultsQueryKey(jobId) });
      if (errorScope === undefined) {
        setBatchEditError(null);
      } else {
        setRowEditErrors((current) => {
          const next = { ...current };
          delete next[errorScope];
          return next;
        });
      }
    },
    onError: (error: Error, { errorScope }) => {
      const message = etsEditSaveErrorMessage(error);
      if (errorScope === undefined) {
        setBatchEditError(message);
        return;
      }
      setRowEditErrors((current) => ({ ...current, [errorScope]: message }));
    },
  });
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
  function fieldsForRow(observationIndex: number, row: EtsRow) {
    const codes = parseWarnings(row.warnings);
    const observation = extraction.data?.observations?.[observationIndex];
    return rowFields(row, codes, observation);
  }

  function draftForRow(observationIndex: number, row: EtsRow): RowEditDraft {
    return rowDrafts[observationIndex] ?? draftFromRow(row, fieldsForRow(observationIndex, row));
  }

  function updateDraftForRow(
    observationIndex: number,
    row: EtsRow,
    update: (draft: RowEditDraft) => RowEditDraft,
  ) {
    const previous =
      rowDraftsRef.current[observationIndex] ??
      rowDrafts[observationIndex] ??
      draftFromRow(row, fieldsForRow(observationIndex, row));
    const next = { ...rowDraftsRef.current, [observationIndex]: update(previous) };
    rowDraftsRef.current = next;
    setRowDrafts(next);
  }

  function dispatchRowSave(observationIndex: number, fallbackRow?: EtsRow): boolean {
    const baselineRow =
      queryClient.getQueryData<EtsRowsResponse>(resultsQueryKey(jobId))?.rows[observationIndex] ??
      results.data?.rows[observationIndex] ??
      fallbackRow;
    if (baselineRow === undefined) {
      return false;
    }
    const draft =
      rowDraftsRef.current[observationIndex] ??
      draftFromRow(baselineRow, fieldsForRow(observationIndex, baselineRow));
    const extractorRow = extractorRowsRef.current?.[observationIndex] ?? baselineRow;
    const ops = buildEtsEditOps(observationIndex, baselineRow, extractorRow, draft);
    if (ops.length === 0) {
      return false;
    }
    saveInFlightRef.current = true;
    setSavingRowIndex(observationIndex);
    saveEdits.mutate(
      { ops, errorScope: observationIndex },
      {
        onSuccess: () => {
          const body = queryClient.getQueryData<EtsRowsResponse>(resultsQueryKey(jobId));
          const savedRow = body?.rows[observationIndex];
          if (savedRow === undefined) {
            return;
          }
          // Compute and update ref synchronously before onSettled drains the next queued row.
          const previous = rowDraftsRef.current[observationIndex] ?? draft;
          const synced = syncDraftAfterSave(
            savedRow,
            fieldsForRow(observationIndex, savedRow),
            previous,
            ops,
          );
          const next = { ...rowDraftsRef.current, [observationIndex]: synced };
          rowDraftsRef.current = next;
          setRowDrafts(next);
        },
        onSettled: () => {
          saveInFlightRef.current = false;
          setSavingRowIndex(null);
          drainPendingSaves();
        },
      },
    );
    return true;
  }

  function drainPendingSaves() {
    while (!saveInFlightRef.current) {
      const nextIter = pendingSaveRowsRef.current.values().next();
      if (nextIter.done) {
        return;
      }
      const nextRow = nextIter.value;
      pendingSaveRowsRef.current.delete(nextRow);
      if (dispatchRowSave(nextRow)) {
        return;
      }
    }
  }

  function saveRow(observationIndex: number, row: EtsRow) {
    if (saveInFlightRef.current || saveEdits.isPending) {
      pendingSaveRowsRef.current.add(observationIndex);
      return;
    }
    if (!dispatchRowSave(observationIndex, row)) {
      drainPendingSaves();
    }
  }

  function editPropsForRow(observationIndex: number, row: EtsRow): FieldListEditProps | undefined {
    if (!tableEditMode || results.data === undefined) {
      return undefined;
    }
    const draft = draftForRow(observationIndex, row);
    const extractorRow = extractorRowsRef.current?.[observationIndex] ?? row;
    return {
      draft,
      extractorRow,
      onDraftChange: (update) => updateDraftForRow(observationIndex, row, update),
      onAutoSave: () => saveRow(observationIndex, row),
      saving: savingRowIndex === observationIndex,
      error: rowEditErrors[observationIndex] ?? null,
    };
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

  function collectPendingEditOps(): components["schemas"]["JobEtsEditOp"][] {
    const rowsBody =
      queryClient.getQueryData<EtsRowsResponse>(resultsQueryKey(jobId)) ?? results.data;
    if (rowsBody === undefined) {
      return [];
    }
    const ops: components["schemas"]["JobEtsEditOp"][] = [];
    for (const key of Object.keys(rowDraftsRef.current)) {
      const observationIndex = Number(key);
      if (!Number.isInteger(observationIndex)) {
        continue;
      }
      const baselineRow = rowsBody.rows[observationIndex];
      if (baselineRow === undefined) {
        continue;
      }
      const draft = rowDraftsRef.current[observationIndex];
      if (draft === undefined) {
        continue;
      }
      const extractorRow = extractorRowsRef.current?.[observationIndex] ?? baselineRow;
      ops.push(...buildEtsEditOps(observationIndex, baselineRow, extractorRow, draft));
    }
    return ops;
  }

  const collectPendingEditOpsRef = useRef(collectPendingEditOps);
  collectPendingEditOpsRef.current = collectPendingEditOps;

  usePageHideFlush(
    tableEditMode,
    () => {
      const ops = collectPendingEditOpsRef.current();
      if (ops.length === 0) {
        return;
      }
      patchJobEtsEditsKeepalive(jobId, ops);
    },
    () => {
      const ops = collectPendingEditOpsRef.current();
      if (ops.length === 0) {
        return false;
      }
      if (ops.length > MAX_PATCH_ETS_EDITS) {
        return true;
      }
      return new TextEncoder().encode(JSON.stringify({ edits: ops })).length > SAFE_KEEPALIVE_BYTES;
    },
  );

  // Every open list uses the widest label among them, so the values share one left edge.
  // Labels stay single-line (`white-space: nowrap`) inside a `justify-items: start` track,
  // so reading their width needs no prior `--field-label: max-content` write and avoids
  // forced write-then-read layout thrashing.
  // biome-ignore lint/correctness/useExhaustiveDependencies: rerun after the open lists or the rows change.
  useLayoutEffect(() => {
    const root = resultsRef.current;
    if (!root) {
      return;
    }
    if (expanded.size === 0) {
      root.style.removeProperty("--field-label");
      return;
    }
    const labels = root.querySelectorAll<HTMLElement>(".results-field dt, .results-field-name");
    let max = 0;
    for (const label of labels) {
      max = Math.max(max, label.getBoundingClientRect().width);
    }
    if (max > 0) {
      const nextWidth = `${Math.ceil(max)}px`;
      if (root.style.getPropertyValue("--field-label") !== nextWidth) {
        root.style.setProperty("--field-label", nextWidth);
      }
    }
  }, [expanded, hideFlagged, results.data, tableEditMode]);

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

  function exitTableEditMode() {
    pendingSaveRowsRef.current.clear();
    setTableEditMode(false);
    setRowDrafts({});
    rowDraftsRef.current = {};
    extractorRowsRef.current = null;
    setBatchEditError(null);
    setRowEditErrors({});
    setEnterEditError(null);
  }

  function toggleTableEditMode() {
    if (saveInFlightRef.current || saveEdits.isPending) {
      return;
    }
    if (tableEditMode) {
      pendingSaveRowsRef.current.clear();
      const ops = collectPendingEditOps();
      if (ops.length === 0) {
        exitTableEditMode();
        return;
      }
      saveInFlightRef.current = true;
      saveEdits.mutate(
        { ops },
        {
          onSuccess: () => {
            exitTableEditMode();
          },
          onSettled: () => {
            saveInFlightRef.current = false;
          },
        },
      );
      return;
    }
    if (enteringEditMode) {
      return;
    }
    enterEditAbortRef.current?.abort();
    const controller = new AbortController();
    enterEditAbortRef.current = controller;
    setEnteringEditMode(true);
    void getJobEts(jobId, { source: true, signal: controller.signal })
      .then((body) => {
        if (controller.signal.aborted) {
          return;
        }
        extractorRowsRef.current = body.rows;
        setTableEditMode(true);
        setEnterEditError(null);
      })
      .catch(() => {
        if (controller.signal.aborted) {
          return;
        }
        setEnterEditError("Could not load extractor rows for editing. Try again.");
      })
      .finally(() => {
        if (enterEditAbortRef.current === controller) {
          enterEditAbortRef.current = null;
          setEnteringEditMode(false);
        }
      });
  }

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
      <div className="insp-title">
        <h2>Extracted Data</h2>
      </div>
      <ResultsDatasetMeta author={body.author} bibliographicCitation={body.bibliographicCitation} />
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
            {(enterEditError !== null || batchEditError !== null) && (
              <p role="alert" className="results-field-edit-error">
                {enterEditError ?? batchEditError}
              </p>
            )}
            {shown.length > 0 && (
              <div className="results-toolbar-actions">
                <button
                  type="button"
                  className="results-expand-all"
                  data-results-table-edit
                  aria-pressed={tableEditMode}
                  disabled={saveEdits.isPending || enteringEditMode}
                  onClick={() => toggleTableEditMode()}
                >
                  <PenIcon className="results-expand-icon" />
                  {tableEditMode ? "Stop editing" : "Edit"}
                </button>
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
              tableEditMode={tableEditMode}
              editForRow={(observationIndex, row) => editPropsForRow(observationIndex, row)}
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
