import type { components } from "../src/api/schema";
import { EDITABLE_ETS_COLUMNS } from "../src/results/editableEtsColumns";
import {
  editValueTooLong,
  MAX_EDIT_VALUE_LENGTH,
  sanitizeEditValue,
} from "../src/results/editValue";
import { etsSetMatchesExtraction, parseEtsCellValue } from "../src/results/editVocab";
import type { EtsColumn } from "../src/results/fieldLabels";

function parseWarnings(warnings: string): string[] {
  return warnings
    .split("|")
    .map((code) => code.trim())
    .filter((code) => code !== "");
}

function namedFields(code: string): string[] {
  const separator = code.indexOf(":");
  if (separator < 0) {
    return [];
  }
  return code
    .slice(separator + 1)
    .split(",")
    .map((field) => field.trim())
    .filter((field) => field !== "");
}

function handEditedCode(column: string): string {
  return `hand_edited:${column}`;
}

function invalidHandEditCode(storageColumn: string): string {
  return `invalid_hand_edit:${storageColumn}`;
}

type EtsRowsResponse = components["schemas"]["EtsRowsResponse"];
type JobEtsEditOp = components["schemas"]["JobEtsEditOp"];
type EtsRow = components["schemas"]["EtsRow"];

type StoredEdit = {
  observation_index: number;
  column: string;
  value: string;
};

const editsByJob = new Map<string, StoredEdit[]>();

export class MockEtsEditError extends Error {}

export function resetEtsEdits(): void {
  editsByJob.clear();
}

function storageColumn(column: string): string {
  return column === "taxonClass" ? "class" : column;
}

function warningNamesColumn(code: string, column: string): boolean {
  const field = column === "class" ? "taxonClass" : column;
  const named = namedFields(code);
  return named.includes(column) || named.includes(field);
}

function stripWarningsForColumn(warnings: string, column: string): string {
  if (warnings === "") {
    return "";
  }
  const kept = parseWarnings(warnings).filter((code) => !warningNamesColumn(code, column));
  return kept.join(" | ");
}

function appendHandEdited(warnings: string, column: string): string {
  const code = handEditedCode(column);
  const parts = parseWarnings(warnings);
  if (parts.includes(code)) {
    return parts.join(" | ");
  }
  parts.push(code);
  return parts.join(" | ");
}

function appendWarningCode(warnings: string, code: string): string {
  const parts = parseWarnings(warnings);
  if (parts.includes(code)) {
    return parts.join(" | ");
  }
  parts.push(code);
  return parts.join(" | ");
}

function cellText(row: EtsRow, column: string): string {
  const value = row[column as keyof EtsRow];
  if (typeof value === "boolean") {
    return value ? "TRUE" : "FALSE";
  }
  if (value == null || (typeof value === "string" && value.trim() === "")) {
    return "";
  }
  return String(value);
}

function normalizeOp(op: JobEtsEditOp, sourceRow: EtsRow | undefined): JobEtsEditOp {
  if (op.value === null || sourceRow === undefined) {
    return op;
  }
  const stored = storageColumn(op.column);
  const etsColumn = etsColumnFromStorage(stored);
  const extracted = cellText(sourceRow, stored);
  if (etsSetMatchesExtraction(etsColumn, op.value, extracted)) {
    return { ...op, value: null };
  }
  return op;
}

function etsColumnFromStorage(stored: string): EtsColumn {
  if (stored === "class") {
    return "taxonClass" as EtsColumn;
  }
  return stored as EtsColumn;
}

function applyStoredEdit(row: EtsRow, storedColumn: string, raw: string): EtsRow {
  const etsColumn = etsColumnFromStorage(storedColumn);
  let warnings = stripWarningsForColumn(row.warnings, storedColumn);
  const jsonKey = storedColumn as keyof EtsRow;
  if (raw === "") {
    warnings = appendHandEdited(warnings, storedColumn);
    return { ...row, warnings, [jsonKey]: null };
  }
  try {
    const parsed = parseEtsCellValue(etsColumn, raw);
    warnings = appendHandEdited(warnings, storedColumn);
    return { ...row, warnings, [jsonKey]: parsed as EtsRow[keyof EtsRow] };
  } catch (error) {
    if (etsColumn === "sex" || etsColumn === "basisOfRecord" || etsColumn === "aggregateMeasure") {
      warnings = appendWarningCode(warnings, invalidHandEditCode(storedColumn));
      return { ...row, warnings };
    }
    const message = error instanceof Error ? error.message : "invalid cell value";
    throw new MockEtsEditError(message);
  }
}

function sanitizeOp(op: JobEtsEditOp): JobEtsEditOp {
  if (op.value === null) {
    return op;
  }
  return { ...op, value: sanitizeEditValue(op.value) };
}

function validateOp(op: JobEtsEditOp, rowCount: number): void {
  if (op.observation_index < 0 || op.observation_index >= rowCount) {
    throw new MockEtsEditError("observation_index out of range");
  }
  const stored = storageColumn(op.column);
  if (!EDITABLE_ETS_COLUMNS.includes(stored as EtsColumn)) {
    throw new MockEtsEditError("column is not editable");
  }
  if (op.value !== null) {
    const value = sanitizeEditValue(op.value);
    if (editValueTooLong(value)) {
      throw new MockEtsEditError(
        `${storageColumn(op.column)} must be at most ${MAX_EDIT_VALUE_LENGTH} characters`,
      );
    }
    try {
      parseEtsCellValue(op.column as EtsColumn, value);
    } catch (parseError) {
      const message = parseError instanceof Error ? parseError.message : "invalid cell value";
      throw new MockEtsEditError(message);
    }
  }
}

function dryRunMerge(rows: readonly EtsRow[], projected: StoredEdit[]): void {
  const grouped = new Map<number, StoredEdit[]>();
  for (const edit of projected) {
    const list = grouped.get(edit.observation_index) ?? [];
    list.push(edit);
    grouped.set(edit.observation_index, list);
  }
  for (const [index, rowEdits] of grouped) {
    let current = rows[index];
    if (current === undefined) {
      throw new MockEtsEditError("observation_index out of range");
    }
    for (const edit of rowEdits) {
      current = applyStoredEdit(current, edit.column, edit.value);
    }
  }
}

function project(existing: StoredEdit[], batch: JobEtsEditOp[]): StoredEdit[] {
  const byKey = new Map<string, StoredEdit>();
  for (const edit of existing) {
    byKey.set(`${edit.observation_index}:${edit.column}`, edit);
  }
  for (const op of batch) {
    const column = storageColumn(op.column);
    const key = `${op.observation_index}:${column}`;
    if (op.value === null) {
      byKey.delete(key);
      continue;
    }
    byKey.set(key, {
      observation_index: op.observation_index,
      column,
      value: op.value,
    });
  }
  return [...byKey.values()].sort(
    (left, right) =>
      left.observation_index - right.observation_index || left.column.localeCompare(right.column),
  );
}

export function applyEtsEditPatch(
  jobId: string,
  body: components["schemas"]["PatchJobEtsEditsRequest"],
  sourceRows?: readonly EtsRow[],
) {
  const rowCount = sourceRows?.length ?? 0;
  const sanitized = body.edits.map((op) => sanitizeOp(op));
  for (const op of sanitized) {
    validateOp(op, rowCount);
  }
  const normalized = sanitized.map((op) => normalizeOp(op, sourceRows?.[op.observation_index]));
  const existing = editsByJob.get(jobId) ?? [];
  const projected = project(existing, normalized);
  if (sourceRows !== undefined) {
    dryRunMerge(sourceRows, projected);
  }
  editsByJob.set(jobId, projected);
  return { applied: normalized.length };
}

export function mergeEtsResponse(jobId: string, body: EtsRowsResponse): EtsRowsResponse {
  const edits = editsByJob.get(jobId);
  if (edits === undefined || edits.length === 0) {
    return body;
  }
  const rows = body.rows.map((row) => ({ ...row }));
  const byIndex = new Map<number, StoredEdit[]>();
  for (const edit of edits) {
    const list = byIndex.get(edit.observation_index) ?? [];
    list.push(edit);
    byIndex.set(edit.observation_index, list);
  }
  for (const [index, rowEdits] of byIndex) {
    const row = rows[index];
    if (row === undefined) {
      continue;
    }
    let current = row;
    for (const edit of rowEdits) {
      current = applyStoredEdit(current, edit.column, edit.value);
    }
    rows[index] = current;
  }
  return { ...body, rows };
}
