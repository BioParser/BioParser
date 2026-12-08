import type { EtsRow } from "../api/client";
import type { components } from "../api/schema";
import { sanitizeEditValue } from "./editValue";
import { wireCellText } from "./editVocab";
import { ETS_COLUMNS } from "./etsColumns";
import type { EtsColumn } from "./fieldLabels";
import { rowCellText } from "./fields";
import { isHandEdited, parseWarnings } from "./warnings";

const ETS_COLUMN_ORDER = new Map<string, number>(
  ETS_COLUMNS.map((column, index) => [column, index]),
);

type JobEtsEditOp = components["schemas"]["JobEtsEditOp"];

export type RowEditDraft = {
  /** Cell text while editing; missing means the column is not in the edit list. */
  values: Partial<Record<EtsColumn, string>>;
  /** Columns added through Add field but not saved yet. */
  added: ReadonlySet<EtsColumn>;
  /** Columns the curator chose Revert on before Done. */
  reverted: ReadonlySet<EtsColumn>;
  /** Cleared and persisted; stay in the editor as empty until edit mode ends. */
  emptied: ReadonlySet<EtsColumn>;
  /** Last saved or loaded values; used to detect local edits. */
  baseline: Partial<Record<EtsColumn, string>>;
};

export function emptyDraft(): RowEditDraft {
  return {
    values: {},
    added: new Set(),
    reverted: new Set(),
    emptied: new Set(),
    baseline: {},
  };
}

export function draftFromRow(row: EtsRow, fields: readonly { column: EtsColumn }[]): RowEditDraft {
  const values: Partial<Record<EtsColumn, string>> = {};
  const emptied = new Set<EtsColumn>();
  for (const field of fields) {
    const text = wireCellText(row, field.column);
    if (text !== "") {
      values[field.column] = text;
    }
  }
  for (const code of parseWarnings(row.warnings)) {
    if (!isHandEdited(code)) {
      continue;
    }
    const column = code.slice("hand_edited:".length) as EtsColumn;
    if (column in values) {
      continue;
    }
    values[column] = "";
    emptied.add(column);
  }
  return {
    values: { ...values },
    added: new Set(),
    reverted: new Set(),
    emptied,
    baseline: { ...values },
  };
}

export function syncDraftAfterSave(
  row: EtsRow,
  fields: readonly { column: EtsColumn }[],
  previous: RowEditDraft,
  applied: JobEtsEditOp[],
): RowEditDraft {
  const synced = draftFromRow(row, fields);
  const emptied = new Set<EtsColumn>([...previous.emptied, ...synced.emptied]);
  for (const op of applied) {
    const column = op.column as EtsColumn;
    if (op.action === "clear") {
      emptied.add(column);
    } else if (op.action === "set" || op.action === "revert") {
      emptied.delete(column);
    }
  }
  const added = new Set(previous.added);
  const values: Partial<Record<EtsColumn, string>> = { ...synced.values };
  const baseline: Partial<Record<EtsColumn, string>> = { ...synced.baseline };
  for (const column of added) {
    const persisted = wireCellText(row, column);
    if (persisted !== "") {
      values[column] = persisted;
      baseline[column] = persisted;
      continue;
    }
    values[column] = previous.values[column] ?? "";
    baseline[column] = previous.baseline[column] ?? "";
  }
  for (const column of emptied) {
    values[column] = "";
    baseline[column] = "";
  }
  return { values, added, reverted: new Set(), emptied, baseline };
}

export function visibleEditColumns(
  draft: RowEditDraft,
  seeds: readonly EtsColumn[] = [],
): EtsColumn[] {
  const columns = new Set<EtsColumn>([
    ...seeds,
    ...(Object.keys(draft.values) as EtsColumn[]),
    ...draft.added,
    ...draft.emptied,
  ]);
  return [...columns].sort(
    (left, right) =>
      (ETS_COLUMN_ORDER.get(left) ?? Number.MAX_SAFE_INTEGER) -
      (ETS_COLUMN_ORDER.get(right) ?? Number.MAX_SAFE_INTEGER),
  );
}

export function draftInputValue(draft: RowEditDraft, column: EtsColumn): string {
  return draft.values[column] ?? "";
}

function extractorCellText(row: EtsRow, column: EtsColumn): string {
  return wireCellText(row, column);
}

export function buildEtsEditOps(
  observationIndex: number,
  _mergedRow: EtsRow,
  extractorRow: EtsRow,
  draft: RowEditDraft,
): JobEtsEditOp[] {
  const ops: JobEtsEditOp[] = [];
  const touched = new Set<EtsColumn>([
    ...(Object.keys(draft.values) as EtsColumn[]),
    ...draft.added,
    ...draft.reverted,
    ...draft.emptied,
  ]);

  for (const column of touched) {
    if (draft.reverted.has(column)) {
      ops.push({ observation_index: observationIndex, column, action: "revert" });
      continue;
    }
    const next = draft.values[column] ?? "";
    const extracted = extractorCellText(extractorRow, column);

    if (draft.added.has(column)) {
      const saved = draft.baseline[column] ?? "";
      const merged = rowCellText(_mergedRow[column]) ?? "";
      if (next === "") {
        if (saved !== "" || merged !== "") {
          ops.push({ observation_index: observationIndex, column, action: "clear" });
        }
        continue;
      }
      if (next === extracted) {
        continue;
      }
      if (next !== saved) {
        ops.push({
          observation_index: observationIndex,
          column,
          action: "set",
          value: sanitizeEditValue(next),
        });
      }
      continue;
    }

    const saved = draft.baseline[column] ?? "";
    if (next !== saved) {
      if (next === "") {
        ops.push({ observation_index: observationIndex, column, action: "clear" });
      } else if (next === extracted) {
        ops.push({ observation_index: observationIndex, column, action: "revert" });
      } else {
        ops.push({
          observation_index: observationIndex,
          column,
          action: "set",
          value: sanitizeEditValue(next),
        });
      }
    }
  }
  return ops;
}

export function draftHasChanges(
  observationIndex: number,
  mergedRow: EtsRow,
  extractorRow: EtsRow,
  draft: RowEditDraft,
): boolean {
  return buildEtsEditOps(observationIndex, mergedRow, extractorRow, draft).length > 0;
}
