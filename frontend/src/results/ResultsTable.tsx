import { Fragment, type MouseEvent } from "react";
import { ApiError, type EtsRow, type Observation } from "../api/client";
import { shouldRetry } from "../api/queryClient";
import { FieldList } from "./FieldList";
import { otherCodes, rowFields } from "./fields";
import { reportedText, taxonText, traitText } from "./format";
import { Flag } from "./ResultMarks";

type Entry = {
  row: EtsRow;
  index: number;
  codes: string[];
  // At least one code flags the row (see INFORMATIONAL in warnings.ts).
  flagged: boolean;
};

// Taxon, Trait, and Reported value each combine several ETS columns (see format.ts), so they
// keep names of their own.
const HEADINGS = ["", "No.", "Taxon", "Trait", "Reported value", "Flags"];

export function ResultsTable({
  entries,
  selectedIndex,
  onSelect,
  onField,
  inspectorOpen,
  observations,
  expanded,
  onToggleFields,
  tableEditMode,
  editForRow,
}: {
  entries: Entry[];
  selectedIndex: number | null;
  onSelect: (observationIndex: number) => void;
  onField?: (observationIndex: number, column: string) => void;
  inspectorOpen: boolean;
  observations?: Observation[];
  expanded: ReadonlySet<number>;
  onToggleFields: (observationIndex: number) => void;
  tableEditMode: boolean;
  editForRow?: (
    observationIndex: number,
    row: EtsRow,
    fields: ReturnType<typeof rowFields>,
  ) => import("./FieldList").FieldListEditProps | undefined;
}) {
  // With the inspector open, a click selects the row and opens its field list. Clicking the
  // selected row again only toggles that list; selection stays. With the inspector closed there
  // is nothing to select, so a click only opens or closes that list. The chevron does the same.
  function handleRowClick(event: MouseEvent<HTMLTableRowElement>, index: number) {
    if (event.target instanceof Element && event.target.closest("button, a, input")) {
      return;
    }
    if (!inspectorOpen) {
      onToggleFields(index);
      return;
    }
    if (index === selectedIndex) {
      onToggleFields(index);
      return;
    }
    onSelect(index);
  }
  return (
    // biome-ignore lint/a11y/noNoninteractiveTabindex: scroll regions need keyboard access
    <section className="jobs-scroll results-scroll" aria-label="Observations" tabIndex={0}>
      <table className="jobs-table results-table">
        <caption>Observations, in extraction order</caption>
        <colgroup>
          <col className="results-col-chevron" />
          <col className="results-col-no" />
          <col className="results-col-taxon" />
          <col className="results-col-trait" />
          <col className="results-col-value" />
          <col className="results-col-flags" />
        </colgroup>
        <thead>
          <tr>
            {HEADINGS.map((heading) => (
              <th key={heading || "toggle"} scope="col">
                {heading}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {entries.map(({ row, index, codes, flagged }) => {
            const selected = index === selectedIndex && inspectorOpen;
            const taxon = taxonText(row);
            const trait = traitText(row);
            const reported = reportedText(row);
            const observation = observations?.[index];
            const fields = rowFields(row, codes, observation);
            const open = expanded.has(index);
            const fieldsId = `results-fields-${index}`;
            return (
              <Fragment key={row.measurementID}>
                <tr
                  className={selected ? "results-selected" : undefined}
                  aria-current={selected ? "true" : undefined}
                  onClick={(event) => handleRowClick(event, index)}
                >
                  <td className="results-chevron-cell">
                    <button
                      type="button"
                      className="results-chevron"
                      aria-expanded={open}
                      aria-controls={open ? fieldsId : undefined}
                      aria-label={`${open ? "Hide" : "Show"} fields of observation ${index + 1}`}
                      onClick={(event) => {
                        event.stopPropagation();
                        onToggleFields(index);
                      }}
                    >
                      <span aria-hidden="true">
                        <svg
                          className="results-chevron-icon"
                          viewBox="0 0 16 16"
                          aria-hidden="true"
                        >
                          {open ? (
                            <path d="M3.25 5.75 8 10.5l4.75-4.75" />
                          ) : (
                            <path d="M5.75 3.25 10.5 8l-4.75 4.75" />
                          )}
                        </svg>
                      </span>
                    </button>
                  </td>
                  <td>
                    <span className="results-open">{index + 1}</span>
                  </td>
                  <td className="results-taxon">
                    {taxon ?? <span className="results-empty results-missing">Not reported</span>}
                  </td>
                  <td className="results-trait">
                    {trait ?? <span className="results-empty">Not reported</span>}
                  </td>
                  <td>{reported ?? <span className="results-empty">Not reported</span>}</td>
                  <td>
                    <Flag codes={codes} flagged={flagged} />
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
                        onField={
                          inspectorOpen && onField && !tableEditMode
                            ? (column) => onField(index, column)
                            : undefined
                        }
                        edit={editForRow?.(index, row, fields)}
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

export function rowCount(count: number): string {
  return count === 1 ? "1 row" : `${count} rows`;
}

export function resultsError(error: Error): { message: string; canRetry: boolean } {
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
