import { Fragment, type MouseEvent, useState } from "react";
import { ApiError, type EtsRow, type EtsRowsResponse } from "../api/client";
import { shouldRetry } from "../api/queryClient";
import { type EvidenceField, fieldEvidence, parseEvidenceField } from "../evidence/fieldEvidence";
import type { Observation } from "../evidence/quotation";
import { useObservations } from "../evidence/useEvidenceArtifacts";
import { toCsv } from "./csv";
import { FIELD_LABELS } from "./fieldLabels";
import { type Field, otherCodes, rowFields } from "./fields";
import { downloadName } from "./fileName";
import { reportedText, taxonText } from "./format";
import { saveFile } from "./saveFile";
import { useJobResults } from "./useJobResults";
import { flagsRow, informationalLabel, parseWarnings, warningText } from "./warnings";

interface JobResultsProps {
  jobId: string;
  displayName: string | null;
  // The observation whose evidence is open, from 0, or null.
  selectedIndex: number | null;
  onSelect: (observationIndex: number, field?: EvidenceField) => void;
}

// A done job's observations: one table row per ETS row, the warnings of each, and the
// downloads. Both files are built here from the loaded response.
export function JobResults({ jobId, displayName, selectedIndex, onSelect }: JobResultsProps) {
  const results = useJobResults(jobId);
  const [hideFlagged, setHideFlagged] = useState(false);
  // The observations whose fields are listed. Kept here, so hiding flagged rows and showing
  // them again does not close them.
  const [expanded, setExpanded] = useState<ReadonlySet<number>>(new Set());
  const observations = useObservations(jobId, expanded.size > 0);
  function toggleFields(observationIndex: number) {
    setExpanded((open) => {
      const next = new Set(open);
      if (!next.delete(observationIndex)) {
        next.add(observationIndex);
      }
      return next;
    });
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
  // The position in the response is the observation's index in the extraction artifact:
  // the API returns the rows in observation order. It stays the same when rows are hidden.
  const entries = body.rows.map((row, index) => {
    const codes = parseWarnings(row.warnings);
    return { row, index, codes, flagged: codes.some(flagsRow) };
  });
  const flaggedCount = entries.filter((entry) => entry.flagged).length;
  const shown = hideFlagged ? entries.filter((entry) => !entry.flagged) : entries;

  return (
    <div className="results">
      <Downloads jobId={jobId} displayName={displayName} body={body} />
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
}: {
  jobId: string;
  displayName: string | null;
  body: EtsRowsResponse;
}) {
  // The files hold every row: hiding flagged rows changes only the table.
  function downloadCsv() {
    const csv = new Blob([toCsv(body.rows)], { type: "text/csv;charset=utf-8" });
    saveFile(downloadName(displayName, jobId, "csv"), csv);
  }
  function downloadJson() {
    const json = new Blob([`${JSON.stringify(body, null, 2)}\n`], { type: "application/json" });
    saveFile(downloadName(displayName, jobId, "json"), json);
  }
  return (
    <div className="results-downloads">
      <button type="button" onClick={downloadCsv}>
        Download CSV
      </button>
      <button type="button" onClick={downloadJson}>
        Download JSON
      </button>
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
}: {
  entries: Entry[];
  selectedIndex: number | null;
  onSelect: (observationIndex: number, field?: EvidenceField) => void;
  expanded: ReadonlySet<number>;
  onToggleFields: (observationIndex: number) => void;
  observations: Observation[];
}) {
  // A click anywhere on a row opens its evidence, except on a control inside it, such as
  // the fields toggle. The button in the first cell is the keyboard path. The fields row
  // below an expanded row does not open the evidence.
  function handleRowClick(event: MouseEvent<HTMLTableRowElement>, index: number) {
    if (event.target instanceof Element && event.target.closest("button, a, input")) {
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
                        observationNumber={index + 1}
                        observation={observations[index]}
                        onSelect={(field) => onSelect(index, field)}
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
  observationNumber,
  observation,
  onSelect,
}: {
  fields: Field[];
  otherCodes: string[];
  observationNumber: number;
  observation: Observation | undefined;
  onSelect: (field: EvidenceField) => void;
}) {
  return (
    <div className="results-fields">
      <dl aria-label={`Fields of observation ${observationNumber}`}>
        {fields.map((field) => (
          <div key={field.column} className="results-field">
            <dt>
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
                  {field.label}
                </button>
              ) : (
                field.label
              )}
            </dt>
            <dd>
              {field.value === null ? (
                <span className="results-empty">Empty</span>
              ) : (
                <span className="results-field-value">{field.value}</span>
              )}
              {field.codes.map((code) => (
                <FieldWarning key={code} code={code} />
              ))}
            </dd>
          </div>
        ))}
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
