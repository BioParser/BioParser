import type { EtsRow } from "../api/client";
import { ETS_COLUMNS } from "./etsColumns";
import { type EtsColumn, FIELD_LABELS } from "./fieldLabels";
import { namedFields } from "./warnings";

// The 19 row-level measurement and curator columns from docs/annotation.md (dataset
// bibliographicCitation is stored once on the dataset and appended on CSV export). Always
// shown in an expanded row's field list so empty columns remain visible and editable before
// CSV/JSON export.
export const ANNOTATION_COLUMNS = [
  "verbatimTraitName",
  "scientificName",
  "verbatimScientificName",
  "verbatimTraitValue",
  "verbatimTraitUnit",
  "taxonRank",
  "sex",
  "lifeStage",
  "measurementMethod",
  "measurementRemarks",
  "measurementDeterminedBy",
  "statisticalMethod",
  "individualCount",
  "dispersion",
  "measurementValue_min",
  "measurementValue_max",
  "measurementAccuracy",
  "references",
  "verbatimLocality",
] as const satisfies readonly EtsColumn[];

export type AnnotationColumn = (typeof ANNOTATION_COLUMNS)[number];
export type RowEdits = Partial<Record<AnnotationColumn, string | null>>;

const ANNOTATION_SET: ReadonlySet<EtsColumn> = new Set(ANNOTATION_COLUMNS);
const REQUIRED_TEXT_COLUMNS: ReadonlySet<AnnotationColumn> = new Set(["verbatimTraitName"]);

export interface Field {
  column: EtsColumn;
  label: string;
  // The value as text, or null for an empty column.
  value: string | null;
  // The warning codes that name this column, in the row's order.
  codes: string[];
  // True for the annotation.md row columns, which curators can edit in-browser before export.
  editable: boolean;
}

export function isAnnotationColumn(column: EtsColumn): column is AnnotationColumn {
  return ANNOTATION_SET.has(column);
}

export function normalizeEditedValue(column: AnnotationColumn, raw: string): string | null {
  if (REQUIRED_TEXT_COLUMNS.has(column)) {
    return raw;
  }
  return raw.trim() === "" ? null : raw;
}

export function applyRowEdits(row: EtsRow, edits: RowEdits | undefined): EtsRow {
  if (edits === undefined) {
    return row;
  }
  const updated: EtsRow = { ...row };
  for (const column of ANNOTATION_COLUMNS) {
    if (!(column in edits)) {
      continue;
    }
    const next = edits[column];
    if (column === "verbatimTraitName") {
      updated[column] = next ?? "";
    } else {
      updated[column] = next ?? null;
    }
    if (column === "scientificName" && updated.scientificName !== row.scientificName) {
      updated.taxonID = null;
    }
  }
  return updated;
}

// The row's fields in ETS column order: the annotation.md row columns (even when empty), every
// other column with a value, and any empty column named by a warning. `warnings` is left out:
// each field shows the codes that name it, and otherCodes() lists the rest.
export function rowFields(row: EtsRow, codes: readonly string[]): Field[] {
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
    const value = fieldText(row[column]);
    const named = byColumn.get(column) ?? [];
    const editable = ANNOTATION_SET.has(column);
    if (value !== null || named.length > 0 || editable) {
      fields.push({ column, label: FIELD_LABELS[column], value, codes: named, editable });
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
function fieldText(value: string | boolean | null | undefined): string | null {
  if (typeof value === "boolean") {
    return value ? "Yes" : "No";
  }
  if (value == null || value.trim() === "") {
    return null;
  }
  return value;
}
