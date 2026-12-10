import type { EtsRow, Observation } from "../api/client";
import { observationHasCitation } from "./citation";
import { ETS_COLUMNS } from "./etsColumns";
import { observationKeysForColumn } from "./etsMapping";
import { type EtsColumn, FIELD_LABELS } from "./fieldLabels";
import { namedFields } from "./warnings";

export type Field = {
  column: EtsColumn;
  label: string;
  // The value as text, or null for an empty column.
  value: string | null;
  // The warning codes that name this column, in the row's order.
  codes: string[];
  // True when the extraction cites this column on the PDF.
  clickable: boolean;
};

// The row's fields in ETS column order: a column with a value, and an empty column a warning
// names. `warnings` is left out: each field shows the codes that name it, and otherCodes()
// lists the rest.
function hasCitation(observation: Observation, column: EtsColumn): boolean {
  if (column === "warnings") {
    return false;
  }
  for (const key of observationKeysForColumn(column)) {
    if (observationHasCitation(observation, key)) {
      return true;
    }
  }
  return false;
}

export function rowFields(
  row: EtsRow,
  codes: readonly string[],
  observation?: Observation,
): Field[] {
  const byColumn = new Map<string, string[]>();
  for (const code of codes) {
    for (const column of namedFields(code)) {
      const named = byColumn.get(column);
      if (named === undefined) {
        byColumn.set(column, [code]);
      } else if (!named.includes(code)) {
        named.push(code);
      }
    }
  }
  const fields: Field[] = [];
  for (const column of ETS_COLUMNS) {
    if (column === "warnings") {
      continue;
    }
    const value = rowCellText(row[column]);
    const named = byColumn.get(column) ?? [];
    if (value !== null || named.length > 0) {
      fields.push({
        column,
        label: FIELD_LABELS[column],
        value,
        codes: named,
        clickable: observation !== undefined && hasCitation(observation, column),
      });
    }
  }
  return fields;
}

// The row's codes that name none of its fields, each once: a code without a column, or one
// that names only columns ETS does not have. The field list shows them after the fields, so
// every code of the row has a place.
export function otherCodes(fields: readonly Field[], codes: readonly string[]): string[] {
  const placed = new Set(fields.flatMap((field) => field.codes));
  return [...new Set(codes)].filter((code) => !placed.has(code));
}

// aggregateMeasure is the only column that is not text.
export function rowCellText(value: string | boolean | null | undefined): string | null {
  if (value === true || value === "TRUE") {
    return "Yes";
  }
  if (value === false || value === "FALSE") {
    return "No";
  }
  if (value == null || value.trim() === "") {
    return null;
  }
  return value;
}
