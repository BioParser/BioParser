import { useQueryClient } from "@tanstack/react-query";
import { Fragment, type MouseEvent, useCallback, useEffect, useRef, useState } from "react";
import { getRemovedReason } from "../api/apiKey";
import {
  ApiError,
  type EtsRow,
  type EtsRowPatch,
  type EtsRowsResponse,
  updateJobEts,
} from "../api/client";
import { shouldRetry } from "../api/queryClient";
import { type EvidenceField, fieldEvidence, parseEvidenceField } from "../evidence/fieldEvidence";
import type { Observation } from "../evidence/quotation";
import { useObservations } from "../evidence/useEvidenceArtifacts";
import { toCsv } from "./csv";
import { FIELD_LABELS } from "./fieldLabels";
import {
  type AnnotationColumn,
  applyRowEdits,
  type Field,
  isAnnotationColumn,
  normalizeEditedValue,
  otherCodes,
  type RowEdits,
  rowFields,
} from "./fields";
import { downloadName } from "./fileName";
import { reportedText, taxonText } from "./format";
import { saveFile } from "./saveFile";
import { resultsQueryKey, useJobResults } from "./useJobResults";
import { flagsRow, informationalLabel, parseWarnings, warningText } from "./warnings";

// Debounce typing before auto-saving so rapid keystrokes batch into one PATCH request.
// Blurring an input, downloading, or leaving the page flushes immediately.
export const AUTOSAVE_DEBOUNCE_MS = 400;
const MAX_EDIT_VALUE_LENGTH = 4000;
// Matches UpdateEtsRowsRequest.edits max_length=1000 on the API.
export const MAX_EDITS_PER_PATCH = 1000;
// Browser fetch keepalive bodies are capped at 64 KiB; leave headroom for headers/overhead.
const MAX_KEEPALIVE_BYTES = 60_000;

interface JobResultsProps {
  jobId: string;
  displayName: string | null;
  // The observation whose evidence is open, from 0, or null.
  selectedIndex: number | null;
  onSelect: (observationIndex: number, field?: EvidenceField) => void;
}

type SaveState =
  | { status: "idle" }
  | { status: "saving" }
  | { status: "saved" }
  | { status: "error"; message: string; retryable: boolean };

interface DirtyCell {
  value: string | null;
  rev: number;
}

interface SaveBatchEntry {
  rowIndex: number;
  fields: Partial<Record<AnnotationColumn, string | null>>;
  cells: [AnnotationColumn, DirtyCell][];
}

export function chunkRowPatches(
  edits: readonly EtsRowPatch[],
  maxItems = MAX_EDITS_PER_PATCH,
): EtsRowPatch[][] {
  const chunks: EtsRowPatch[][] = [];
  for (let offset = 0; offset < edits.length; offset += maxItems) {
    chunks.push(edits.slice(offset, offset + maxItems));
  }
  return chunks;
}

function cellKey(observationIndex: number, column: AnnotationColumn): string {
  return `${observationIndex}:${column}`;
}

function isNonRetryableSaveError(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    (error.status === 401 || error.status === 404 || error.status === 409)
  );
}

function validRowDraft(
  rowDraft: RowEdits | undefined,
  rowIndex: number,
  invalidFields: Record<string, string>,
): RowEdits | undefined {
  if (rowDraft === undefined) {
    return undefined;
  }
  let filtered: RowEdits | undefined;
  for (const [column, value] of Object.entries(rowDraft) as [
    AnnotationColumn,
    string | null | undefined,
  ][]) {
    if (cellKey(rowIndex, column) in invalidFields) {
      continue;
    }
    if (filtered === undefined) {
      filtered = {};
    }
    filtered[column] = value;
  }
  return filtered;
}

function saveErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 422 && error.code === "invalid_ets_edit") {
      return error.message;
    }
    if (error.status === 401) {
      return "Changes could not be saved because your API key was rejected.";
    }
    if (error.status === 404) {
      return "Changes could not be saved because this job is no longer available.";
    }
    if (error.status === 409) {
      return "Changes could not be saved because this job's results cannot be edited.";
    }
  }
  return "Changes could not be saved. Try again.";
}

// A done job's observations: one table row per ETS row, the warnings of each, and the
// downloads. Edits auto-save to PATCH /api/jobs/{jobId}/ets and persist in storage.
export function JobResults({ jobId, displayName, selectedIndex, onSelect }: JobResultsProps) {
  const queryClient = useQueryClient();
  const results = useJobResults(jobId);
  const [hideFlagged, setHideFlagged] = useState(false);
  // The observations whose fields are listed. Kept here, so hiding flagged rows and showing
  // them again does not close them.
  const [expanded, setExpanded] = useState<ReadonlySet<number>>(new Set());
  const observations = useObservations(jobId, expanded.size > 0);
  // Optimistic unsaved/in-flight edits per observation index, overlaid on top of server rows.
  const [drafts, setDrafts] = useState<Record<number, RowEdits>>({});
  // Inline validation messages keyed by `${observationIndex}:${column}`.
  const [invalidFields, setInvalidFields] = useState<Record<string, string>>({});
  const [saveState, setSaveState] = useState<SaveState>({ status: "idle" });

  // Refs for serialized, race-free auto-save outside React render closures.
  const dirtyRef = useRef<Map<number, Map<AnnotationColumn, DirtyCell>>>(new Map());
  const inFlightBatchRef = useRef<SaveBatchEntry[] | null>(null);
  const invalidFieldsRef = useRef<Record<string, string>>({});
  const saveStateRef = useRef<SaveState>(saveState);
  saveStateRef.current = saveState;
  const latestRevRef = useRef<Map<string, number>>(new Map());
  const revCounterRef = useRef(0);
  const inFlightRef = useRef(false);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const mountedRef = useRef(true);
  const jobIdRef = useRef(jobId);
  jobIdRef.current = jobId;

  const flushSaves = useCallback(async () => {
    if (timerRef.current !== null) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
    if (dirtyRef.current.size === 0 || inFlightRef.current || getRemovedReason() !== null) {
      return;
    }

    // Snapshot up to MAX_EDITS_PER_PATCH dirty rows so each PATCH stays within the API limit;
    // remaining rows drain serially in the finally block once this request succeeds.
    const batch: SaveBatchEntry[] = [];
    const takenRows: number[] = [];
    for (const [rowIndex, cols] of dirtyRef.current.entries()) {
      if (batch.length >= MAX_EDITS_PER_PATCH) {
        break;
      }
      takenRows.push(rowIndex);
      const fields: Partial<Record<AnnotationColumn, string | null>> = {};
      const cells: [AnnotationColumn, DirtyCell][] = [];
      for (const [column, cell] of cols.entries()) {
        fields[column] = cell.value;
        cells.push([column, cell]);
      }
      if (cells.length > 0) {
        batch.push({ rowIndex, fields, cells });
      }
    }
    for (const rowIndex of takenRows) {
      dirtyRef.current.delete(rowIndex);
    }

    if (batch.length === 0) {
      return;
    }

    const editsPayload: EtsRowPatch[] = batch.map(({ rowIndex, fields }) => ({
      row_index: rowIndex,
      fields,
    }));
    const targetJobId = jobIdRef.current;

    inFlightRef.current = true;
    inFlightBatchRef.current = batch;
    if (mountedRef.current) {
      setSaveState({ status: "saving" });
    }
    let succeeded = false;
    try {
      const updated = await updateJobEts(targetJobId, { edits: editsPayload });
      succeeded = true;
      // Cancel any concurrent GET /ets refetch before writing the PATCH result to cache,
      // so a stale background refetch cannot overwrite the freshly persisted edits.
      await queryClient.cancelQueries({ queryKey: resultsQueryKey(targetJobId), exact: true });
      queryClient.setQueryData(resultsQueryKey(targetJobId), updated);
      if (mountedRef.current) {
        setDrafts((previous) => {
          const next: Record<number, RowEdits> = { ...previous };
          for (const { rowIndex, cells } of batch) {
            const rowDraft = next[rowIndex];
            if (!rowDraft) continue;
            const updatedRow: RowEdits = { ...rowDraft };
            for (const [column, cell] of cells) {
              if (latestRevRef.current.get(cellKey(rowIndex, column)) === cell.rev) {
                delete updatedRow[column];
              }
            }
            if (Object.keys(updatedRow).length === 0) {
              delete next[rowIndex];
            } else {
              next[rowIndex] = updatedRow;
            }
          }
          return next;
        });
        if (dirtyRef.current.size === 0) {
          setSaveState(
            Object.keys(invalidFieldsRef.current).length === 0
              ? { status: "saved" }
              : { status: "idle" },
          );
        }
      }
    } catch (error) {
      const nonRetryable = isNonRetryableSaveError(error);
      if (nonRetryable) {
        // Drop any queued overflow rows too so unmount/beforeunload does not linger after 401/404/409.
        dirtyRef.current.clear();
      } else {
        // Re-queue unsuperseded cells so Retry save sends them without clobbering newer input.
        for (const { rowIndex, cells } of batch) {
          for (const [column, cell] of cells) {
            if (latestRevRef.current.get(cellKey(rowIndex, column)) !== cell.rev) {
              continue;
            }
            let cols = dirtyRef.current.get(rowIndex);
            if (cols === undefined) {
              cols = new Map();
              dirtyRef.current.set(rowIndex, cols);
            }
            if (!cols.has(column)) {
              cols.set(column, cell);
            }
          }
        }
      }
      if (mountedRef.current) {
        setSaveState({
          status: "error",
          message: saveErrorMessage(error),
          retryable: !nonRetryable && dirtyRef.current.size > 0,
        });
      }
    } finally {
      inFlightRef.current = false;
      inFlightBatchRef.current = null;
      // Keep chaining queued dirty edits even after SPA unmount so navigation never drops
      // pending edits or races two concurrent PATCH requests.
      if (succeeded && dirtyRef.current.size > 0 && getRemovedReason() === null) {
        void flushSaves();
      }
    }
  }, [queryClient]);

  // Flush pending or in-flight edits with keepalive on tab close/reload, warn via beforeunload
  // if unsaved/invalid edits remain, and flush serially on SPA unmount.
  useEffect(() => {
    mountedRef.current = true;
    const handlePageHide = () => {
      if (getRemovedReason() !== null) {
        return;
      }
      if (timerRef.current !== null) {
        clearTimeout(timerRef.current);
        timerRef.current = null;
      }
      const merged = new Map<number, Partial<Record<AnnotationColumn, string | null>>>();
      if (inFlightBatchRef.current !== null) {
        for (const { rowIndex, cells } of inFlightBatchRef.current) {
          for (const [column, cell] of cells) {
            if (latestRevRef.current.get(cellKey(rowIndex, column)) !== cell.rev) {
              continue;
            }
            const fields = merged.get(rowIndex) ?? {};
            fields[column] = cell.value;
            merged.set(rowIndex, fields);
          }
        }
      }
      for (const [rowIndex, cols] of dirtyRef.current.entries()) {
        const fields = merged.get(rowIndex) ?? {};
        for (const [column, cell] of cols.entries()) {
          fields[column] = cell.value;
        }
        merged.set(rowIndex, fields);
      }
      if (merged.size === 0) {
        return;
      }
      dirtyRef.current.clear();
      const edits: EtsRowPatch[] = [...merged.entries()].map(([rowIndex, fields]) => ({
        row_index: rowIndex,
        fields,
      }));
      for (const chunk of chunkRowPatches(edits)) {
        const byteLength = new TextEncoder().encode(JSON.stringify({ edits: chunk })).length;
        void updateJobEts(
          jobIdRef.current,
          { edits: chunk },
          { keepalive: byteLength <= MAX_KEEPALIVE_BYTES },
        ).catch(() => {});
      }
    };
    const handleBeforeUnload = (event: BeforeUnloadEvent) => {
      if (
        dirtyRef.current.size > 0 ||
        inFlightRef.current ||
        Object.keys(invalidFieldsRef.current).length > 0 ||
        (saveStateRef.current.status === "error" && saveStateRef.current.retryable)
      ) {
        event.preventDefault();
      }
    };
    window.addEventListener("pagehide", handlePageHide);
    window.addEventListener("beforeunload", handleBeforeUnload);
    return () => {
      mountedRef.current = false;
      window.removeEventListener("pagehide", handlePageHide);
      window.removeEventListener("beforeunload", handleBeforeUnload);
      if (timerRef.current !== null) {
        clearTimeout(timerRef.current);
        timerRef.current = null;
      }
      if (dirtyRef.current.size > 0 && !inFlightRef.current && getRemovedReason() === null) {
        void flushSaves();
      }
    };
  }, [flushSaves]);

  function toggleFields(observationIndex: number) {
    setExpanded((open) => {
      const next = new Set(open);
      if (!next.delete(observationIndex)) {
        next.add(observationIndex);
      }
      return next;
    });
  }

  function editField(observationIndex: number, column: AnnotationColumn, rawValue: string) {
    const nextValue = normalizeEditedValue(column, rawValue);
    const key = cellKey(observationIndex, column);
    const rev = ++revCounterRef.current;
    latestRevRef.current.set(key, rev);

    setDrafts((previous) => ({
      ...previous,
      [observationIndex]: { ...previous[observationIndex], [column]: nextValue },
    }));

    if (column === "verbatimTraitName" && rawValue.trim() === "") {
      const cols = dirtyRef.current.get(observationIndex);
      if (cols !== undefined) {
        cols.delete(column);
        if (cols.size === 0) {
          dirtyRef.current.delete(observationIndex);
        }
      }
      const nextInvalid = {
        ...invalidFieldsRef.current,
        [key]: "Verbatim trait name cannot be empty.",
      };
      invalidFieldsRef.current = nextInvalid;
      setInvalidFields(nextInvalid);
      if (dirtyRef.current.size === 0 && !inFlightRef.current) {
        if (timerRef.current !== null) {
          clearTimeout(timerRef.current);
          timerRef.current = null;
        }
        setSaveState((previous) =>
          previous.status === "error" ? { ...previous, retryable: false } : { status: "idle" },
        );
      }
      return;
    }

    if (key in invalidFieldsRef.current) {
      const nextInvalid = { ...invalidFieldsRef.current };
      delete nextInvalid[key];
      invalidFieldsRef.current = nextInvalid;
      setInvalidFields(nextInvalid);
    }

    let cols = dirtyRef.current.get(observationIndex);
    if (cols === undefined) {
      cols = new Map();
      dirtyRef.current.set(observationIndex, cols);
    }
    cols.set(column, { value: nextValue, rev });

    setSaveState({ status: "saving" });
    if (timerRef.current !== null) {
      clearTimeout(timerRef.current);
    }
    timerRef.current = setTimeout(() => {
      timerRef.current = null;
      void flushSaves();
    }, AUTOSAVE_DEBOUNCE_MS);
  }

  function handleFieldBlur() {
    if (dirtyRef.current.size > 0) {
      void flushSaves();
    }
  }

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
  const effectiveRows = body.rows.map((row, index) => applyRowEdits(row, drafts[index]));
  // Exclude currently invalid draft cells (such as a cleared required verbatimTraitName)
  // from exported CSV/JSON so downloads never emit invalid rows rejected by storage.
  const exportRows = body.rows.map((row, index) =>
    applyRowEdits(row, validRowDraft(drafts[index], index, invalidFields)),
  );
  const exportBody: EtsRowsResponse = { ...body, rows: exportRows };
  const hasInvalidFields = Object.keys(invalidFields).length > 0;
  // The position in the response is the observation's index in the extraction artifact:
  // the API returns the rows in observation order. It stays the same when rows are hidden.
  const entries = effectiveRows.map((row, index) => {
    const codes = parseWarnings(row.warnings);
    return { row, index, codes, flagged: codes.some(flagsRow) };
  });
  const flaggedCount = entries.filter((entry) => entry.flagged).length;
  const shown = hideFlagged ? entries.filter((entry) => !entry.flagged) : entries;

  return (
    <div className="results">
      <Downloads
        jobId={jobId}
        displayName={displayName}
        body={exportBody}
        saveState={saveState}
        hasInvalidFields={hasInvalidFields}
        onBeforeDownload={() => {
          if (dirtyRef.current.size > 0) {
            void flushSaves();
          }
        }}
        onRetrySave={() => {
          void flushSaves();
        }}
      />
      {expanded.size > 0 && observations.isError && (
        <p role="status">
          Field evidence could not be loaded.{" "}
          <button type="button" onClick={() => void observations.refetch()}>
            Retry field evidence
          </button>
        </p>
      )}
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
              Hide flagged rows
            </label>
            <p role="status" className="results-count">
              {hideFlagged
                ? `${rowCount(flaggedCount)} hidden. Showing ${shown.length} of ${entries.length}.`
                : `${rowCount(flaggedCount)} of ${entries.length} flagged.`}
            </p>
          </div>
          {shown.length === 0 ? (
            <p>Every observation is flagged. Clear “Hide flagged rows” to see them.</p>
          ) : (
            <ResultsTable
              entries={shown}
              selectedIndex={selectedIndex}
              onSelect={onSelect}
              expanded={expanded}
              onToggleFields={toggleFields}
              observations={observations.data ?? []}
              onEditField={editField}
              onBlurField={handleFieldBlur}
              invalidFields={invalidFields}
            />
          )}
        </>
      )}
    </div>
  );
}

function Downloads({
  jobId,
  displayName,
  body,
  saveState,
  hasInvalidFields,
  onBeforeDownload,
  onRetrySave,
}: {
  jobId: string;
  displayName: string | null;
  body: EtsRowsResponse;
  saveState: SaveState;
  hasInvalidFields: boolean;
  onBeforeDownload: () => void;
  onRetrySave: () => void;
}) {
  // The files hold every row: hiding flagged rows changes only the table.
  function downloadCsv() {
    onBeforeDownload();
    const csv = new Blob([toCsv(body.rows, body)], { type: "text/csv;charset=utf-8" });
    saveFile(downloadName(displayName, jobId, "csv"), csv);
  }
  function downloadJson() {
    onBeforeDownload();
    const json = new Blob([`${JSON.stringify(body, null, 2)}\n`], { type: "application/json" });
    saveFile(downloadName(displayName, jobId, "json"), json);
  }
  let statusText = "";
  if (saveState.status === "saving") {
    statusText = "Saving changes…";
  } else if (saveState.status === "saved" && !hasInvalidFields) {
    statusText = "All changes saved";
  } else if (saveState.status === "idle" && hasInvalidFields) {
    statusText = "Fix invalid fields to save all changes.";
  }
  return (
    <div className="results-downloads">
      <button type="button" onClick={downloadCsv}>
        Download CSV
      </button>
      <button type="button" onClick={downloadJson}>
        Download JSON
      </button>
      <span role="status" className="results-save-status">
        {statusText}
      </span>
      {saveState.status === "error" && (
        <span role="alert" className="results-save-error">
          {saveState.message}
          {saveState.retryable && (
            <>
              {" "}
              <button type="button" onClick={onRetrySave}>
                Retry save
              </button>
            </>
          )}
        </span>
      )}
    </div>
  );
}

interface Entry {
  row: EtsRow;
  index: number;
  codes: string[];
  // At least one code flags the row (see INFORMATIONAL in warnings.ts).
  flagged: boolean;
}

// Trait shows one ETS column, so it has that column's label. Taxon and Reported value each
// combine several columns (see format.ts), so they keep names of their own.
const HEADINGS = [
  "No.",
  "Taxon",
  FIELD_LABELS.verbatimTraitName,
  "Reported value",
  "Flag",
  "Fields",
];

function ResultsTable({
  entries,
  selectedIndex,
  onSelect,
  expanded,
  onToggleFields,
  observations,
  onEditField,
  onBlurField,
  invalidFields,
}: {
  entries: Entry[];
  selectedIndex: number | null;
  onSelect: (observationIndex: number, field?: EvidenceField) => void;
  expanded: ReadonlySet<number>;
  onToggleFields: (observationIndex: number) => void;
  observations: Observation[];
  onEditField: (observationIndex: number, column: AnnotationColumn, value: string) => void;
  onBlurField: () => void;
  invalidFields: Record<string, string>;
}) {
  // A click anywhere on a row opens its evidence, except on a control inside it, such as
  // the fields toggle. The button in the first cell is the keyboard path. The fields row
  // below an expanded row does not open the evidence.
  function handleRowClick(event: MouseEvent<HTMLTableRowElement>, index: number) {
    if (event.target instanceof Element && event.target.closest("button, a, input, textarea")) {
      return;
    }
    onSelect(index);
  }
  return (
    // biome-ignore lint/a11y/noNoninteractiveTabindex: scroll regions need keyboard access
    <section className="jobs-scroll results-scroll" aria-label="Observations" tabIndex={0}>
      <table className="jobs-table results-table">
        <caption>Observations, in extraction order</caption>
        <thead>
          <tr>
            {HEADINGS.map((heading) => (
              <th key={heading} scope="col">
                {heading}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {entries.map(({ row, index, codes, flagged }) => {
            const selected = index === selectedIndex;
            const taxon = taxonText(row);
            const reported = reportedText(row);
            const fields = rowFields(row, codes);
            const open = expanded.has(index);
            const fieldsId = `results-fields-${index}`;
            return (
              <Fragment key={row.measurementID}>
                <tr
                  className={selected ? "results-selected" : undefined}
                  aria-current={selected ? "true" : undefined}
                  onClick={(event) => handleRowClick(event, index)}
                >
                  <td>
                    <button
                      type="button"
                      className="results-open"
                      aria-label={`Show evidence for observation ${index + 1}`}
                      onClick={() => onSelect(index)}
                    >
                      {index + 1}
                    </button>
                  </td>
                  <td className="results-taxon">
                    {taxon ?? <span className="results-empty">Not reported</span>}
                  </td>
                  <td className="results-trait">{row.verbatimTraitName}</td>
                  <td>{reported ?? <span className="results-empty">Not reported</span>}</td>
                  <td>
                    <Flag codes={codes} flagged={flagged} />
                  </td>
                  <td>
                    <button
                      type="button"
                      className="results-fields-toggle"
                      aria-expanded={open}
                      aria-controls={open ? fieldsId : undefined}
                      aria-label={`${fieldCount(fields.length)} of observation ${index + 1}`}
                      onClick={() => onToggleFields(index)}
                    >
                      <span aria-hidden="true">{open ? "▾ " : "▸ "}</span>
                      {fieldCount(fields.length)}
                    </button>
                  </td>
                </tr>
                {open && (
                  <tr
                    id={fieldsId}
                    className={
                      selected ? "results-fields-row results-selected" : "results-fields-row"
                    }
                  >
                    <td colSpan={HEADINGS.length}>
                      <FieldList
                        fields={fields}
                        otherCodes={otherCodes(fields, codes)}
                        observation={observations[index]}
                        onSelect={(field) => onSelect(index, field)}
                        observationIndex={index}
                        onEditField={(column, value) => onEditField(index, column, value)}
                        onBlurField={onBlurField}
                        invalidFields={invalidFields}
                      />
                    </td>
                  </tr>
                )}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </section>
  );
}

// How many warnings the row has, as text. Each warning is explained in the row's field list,
// next to the field it names. A row with only informational codes is not flagged: the cell
// names them without the flag mark.
function Flag({ codes, flagged }: { codes: string[]; flagged: boolean }) {
  if (codes.length === 0) {
    return <span className="results-empty">None</span>;
  }
  if (!flagged) {
    return <span>{[...new Set(codes.map((code) => informationalLabel(code)))].join(", ")}</span>;
  }
  return (
    <span className="results-flag">
      <span aria-hidden="true">⚑ </span>
      {codes.length === 1 ? "1 warning" : `${codes.length} warnings`}
    </span>
  );
}

// The fields of one observation, in ETS column order. A field that a warning names shows the
// warning next to its value. Codes that name none of the fields come last, so every code of
// the row is explained here.
function FieldList({
  fields,
  otherCodes,
  observation,
  onSelect,
  observationIndex,
  onEditField,
  onBlurField,
  invalidFields,
}: {
  fields: Field[];
  otherCodes: string[];
  observation: Observation | undefined;
  onSelect: (field: EvidenceField) => void;
  observationIndex: number;
  onEditField: (column: AnnotationColumn, value: string) => void;
  onBlurField: () => void;
  invalidFields: Record<string, string>;
}) {
  const observationNumber = observationIndex + 1;
  return (
    <div className="results-fields">
      <dl aria-label={`Fields of observation ${observationNumber}`}>
        {fields.map((field) => {
          const inputId = `obs-${observationNumber}-${field.column}`;
          const editableColumn =
            field.editable && isAnnotationColumn(field.column) ? field.column : null;
          const multiline =
            editableColumn === "measurementRemarks" || (field.value?.includes("\n") ?? false);
          const error = editableColumn
            ? invalidFields[cellKey(observationIndex, editableColumn)]
            : undefined;
          const errorId = `${inputId}-error`;
          return (
            <div key={field.column} className="results-field">
              <dt>
                {editableColumn ? <label htmlFor={inputId}>{field.label}</label> : null}
                {observation !== undefined && fieldEvidence(observation, field.column) !== null ? (
                  <button
                    type="button"
                    className="results-field-evidence"
                    aria-label={`Show evidence for ${field.label} of observation ${observationNumber}`}
                    onClick={() => {
                      const column = parseEvidenceField(field.column);
                      if (column !== null) onSelect(column);
                    }}
                  >
                    {editableColumn ? "Show evidence" : field.label}
                  </button>
                ) : editableColumn ? null : (
                  field.label
                )}
              </dt>
              <dd>
                {editableColumn ? (
                  multiline ? (
                    <textarea
                      id={inputId}
                      className="results-field-input results-field-textarea"
                      rows={2}
                      maxLength={MAX_EDIT_VALUE_LENGTH}
                      value={field.value ?? ""}
                      placeholder="Empty"
                      aria-invalid={error !== undefined || undefined}
                      aria-describedby={error !== undefined ? errorId : undefined}
                      onChange={(event) => onEditField(editableColumn, event.target.value)}
                      onBlur={onBlurField}
                    />
                  ) : (
                    <input
                      id={inputId}
                      type="text"
                      className="results-field-input"
                      maxLength={MAX_EDIT_VALUE_LENGTH}
                      value={field.value ?? ""}
                      placeholder="Empty"
                      aria-invalid={error !== undefined || undefined}
                      aria-describedby={error !== undefined ? errorId : undefined}
                      onChange={(event) => onEditField(editableColumn, event.target.value)}
                      onBlur={onBlurField}
                    />
                  )
                ) : field.value === null ? (
                  <span className="results-empty">Empty</span>
                ) : (
                  <span className="results-field-value">{field.value}</span>
                )}
                {error !== undefined && (
                  <span id={errorId} role="alert" className="results-field-error">
                    {error}
                  </span>
                )}
                {field.codes.map((code) => (
                  <FieldWarning key={code} code={code} />
                ))}
              </dd>
            </div>
          );
        })}
        {otherCodes.length > 0 && (
          <div className="results-field">
            <dt>Other warnings</dt>
            <dd>
              {otherCodes.map((code) => (
                <FieldWarning key={code} code={code} />
              ))}
            </dd>
          </div>
        )}
      </dl>
    </div>
  );
}

// A warning's explanation. A code that flags the row has the flag mark. The code itself is in
// the CSV and the JSON; here it shows only for a code the UI cannot explain yet.
function FieldWarning({ code }: { code: string }) {
  const flagged = flagsRow(code);
  const text = warningText(code);
  return (
    <span className={flagged ? "results-field-warning" : "results-field-warning results-note"}>
      {flagged && <span aria-hidden="true">⚑ </span>}
      {text ?? <code className="results-field-code">{code}</code>}
    </span>
  );
}

function fieldCount(count: number): string {
  return count === 1 ? "1 field" : `${count} fields`;
}

function rowCount(count: number): string {
  return count === 1 ? "1 row" : `${count} rows`;
}

function resultsError(error: Error): { message: string; canRetry: boolean } {
  if (error instanceof ApiError) {
    if (error.status === 500) {
      // artifact_invalid, or job_state_unreadable: read again, they fail the same way.
      return {
        message: "The results of this job cannot be read. No downloads are available.",
        canRetry: false,
      };
    }
    if (error.status === 503) {
      return {
        message: "The results are temporarily unavailable. Try again in a moment.",
        canRetry: true,
      };
    }
    if (error.status === 409) {
      return { message: "This job has no results yet.", canRetry: true };
    }
    if (!shouldRetry(0, error)) {
      return {
        message: "The results could not be loaded. Check your access and try again.",
        canRetry: false,
      };
    }
  }
  return {
    message: "The results could not be loaded. Check the connection and try again.",
    canRetry: true,
  };
}
