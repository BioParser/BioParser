import { useEffect, useRef } from "react";
import type { EtsRow } from "../api/client";
import { EDITABLE_ETS_COLUMNS } from "./editableEtsColumns";
import { etsCellText, isVocabColumn, vocabOptionLabel, vocabOptions } from "./editVocab";
import { type RowEditDraft, visibleEditColumns } from "./etsEditDraft";
import type { EtsColumn } from "./fieldLabels";
import { FIELD_LABELS } from "./fieldLabels";
import type { Field } from "./fields";
import { FieldWarning } from "./ResultMarks";
import { RevertIcon } from "./RowEditIcons";
import { handEditedCode, invalidHandEditNamesColumn, warningStorageKey } from "./warnings";

export type FieldListEditProps = {
  draft: RowEditDraft;
  /** Extraction row (no curator overrides) for Revert and override detection. */
  extractorRow: EtsRow;
  onDraftChange: (update: (draft: RowEditDraft) => RowEditDraft) => void;
  onAutoSave: () => void;
  saving: boolean;
  error: string | null;
};

// The fields of one observation, in ETS column order. A field that a warning names shows the
// warning next to its value. Codes that name none of the fields come last, so every code of
// the row is explained here.
export function FieldList({
  fields,
  otherCodes,
  observationNumber,
  onField,
  edit,
}: {
  fields: Field[];
  otherCodes: string[];
  observationNumber: number;
  onField?: (column: string) => void;
  edit?: FieldListEditProps;
}) {
  if (edit !== undefined) {
    return (
      <EditableFieldList
        fields={fields}
        otherCodes={otherCodes}
        observationNumber={observationNumber}
        edit={edit}
      />
    );
  }
  return (
    <div className="results-fields" data-results-fields data-observation-number={observationNumber}>
      <dl aria-label={`Fields of observation ${observationNumber}`}>
        {fields.map((field) => (
          <FieldRow key={field.column} field={field} onField={onField} />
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

function inputSize(value: string): number {
  const length = value.length;
  if (length === 0) {
    return 8;
  }
  return Math.min(48, Math.max(8, length + 1));
}

function EditableFieldList({
  fields,
  otherCodes,
  observationNumber,
  edit,
}: {
  fields: Field[];
  otherCodes: string[];
  observationNumber: number;
  edit: FieldListEditProps;
}) {
  const rootRef = useRef<HTMLDivElement>(null);
  const onAutoSaveRef = useRef(edit.onAutoSave);
  onAutoSaveRef.current = edit.onAutoSave;
  const fieldByColumn = new Map<string, Field>(fields.map((field) => [field.column, field]));
  const seedColumns = fields.map((field) => field.column);
  const columns = visibleEditColumns(edit.draft, seedColumns);
  function savedBaseline(column: EtsColumn): string {
    return edit.draft.baseline[column] ?? "";
  }

  function extractorBaseline(column: EtsColumn): string {
    return etsCellText(edit.extractorRow, column);
  }

  function columnInputValue(column: EtsColumn): string {
    if (edit.draft.reverted.has(column)) {
      return extractorBaseline(column);
    }
    return edit.draft.values[column] ?? "";
  }

  function columnIsLocallyDirty(column: EtsColumn): boolean {
    const draft = edit.draft;
    if (draft.added.has(column)) {
      return true;
    }
    if (draft.reverted.has(column)) {
      return false;
    }
    return columnInputValue(column) !== savedBaseline(column);
  }

  function hasPersistedOverride(column: EtsColumn): boolean {
    const codes = fieldByColumn.get(column)?.codes ?? [];
    if (codes.some((code) => invalidHandEditNamesColumn(code, column))) {
      return true;
    }
    return savedBaseline(column) !== extractorBaseline(column);
  }

  function columnShowsRevert(column: EtsColumn): boolean {
    const draft = edit.draft;
    if (draft.added.has(column)) {
      return columnInputValue(column) !== "";
    }
    if (draft.reverted.has(column)) {
      return false;
    }
    if (columnIsLocallyDirty(column)) {
      return true;
    }
    return hasPersistedOverride(column);
  }

  function columnShowsHandEditedNotice(column: EtsColumn): boolean {
    if (columnInputValue(column) === "") {
      return draftHasOverrideOrClear(column);
    }
    if (edit.draft.reverted.has(column)) {
      return false;
    }
    return columnIsLocallyDirty(column) || hasPersistedOverride(column);
  }

  function draftHasOverrideOrClear(column: EtsColumn): boolean {
    if (edit.draft.emptied.has(column)) {
      return true;
    }
    return hasPersistedOverride(column) || columnIsLocallyDirty(column);
  }

  const warningsFor = (column: EtsColumn) => {
    const fromRow = fieldByColumn.get(column)?.codes ?? [];
    const invalid = fromRow.filter((code) => invalidHandEditNamesColumn(code, column));
    if (invalid.length > 0) {
      return invalid;
    }
    if (columnShowsHandEditedNotice(column)) {
      const handCode = handEditedCode(warningStorageKey(column));
      if (columnIsLocallyDirty(column)) {
        return [handCode];
      }
      const persistedOther = fromRow.filter((code) => code !== handCode);
      return [...persistedOther, handCode];
    }
    return fromRow;
  };

  function setValue(column: EtsColumn, value: string) {
    edit.onDraftChange((draft) => {
      const reverted = new Set(draft.reverted);
      reverted.delete(column);
      return {
        ...draft,
        reverted,
        values: { ...draft.values, [column]: value },
      };
    });
  }

  function revertField(column: EtsColumn) {
    edit.onDraftChange((draft) => {
      const extracted = extractorBaseline(column);
      if (draft.added.has(column) || extracted === "") {
        const reverted = new Set(draft.reverted);
        reverted.delete(column);
        const emptied = new Set(draft.emptied);
        emptied.add(column);
        return {
          ...draft,
          reverted,
          emptied,
          values: { ...draft.values, [column]: "" },
        };
      }
      const reverted = new Set(draft.reverted);
      reverted.add(column);
      const emptied = new Set(draft.emptied);
      emptied.delete(column);
      return {
        ...draft,
        reverted,
        emptied,
        values: { ...draft.values, [column]: extracted },
      };
    });
  }

  function addField(column: EtsColumn) {
    edit.onDraftChange((draft) => {
      const added = new Set(draft.added);
      added.add(column);
      const reverted = new Set(draft.reverted);
      reverted.delete(column);
      return {
        ...draft,
        added,
        reverted,
        values: { ...draft.values, [column]: draft.values[column] ?? "" },
      };
    });
  }

  useEffect(() => {
    const root = rootRef.current;
    if (root === null) {
      return undefined;
    }
    function handleFocusOut() {
      const el = rootRef.current;
      if (el === null) {
        return;
      }
      // relatedTarget is often null when tabbing between inputs; defer and check activeElement.
      window.setTimeout(() => {
        const active = document.activeElement;
        if (active instanceof Node && el.contains(active)) {
          return;
        }
        if (active instanceof Element && active.closest(".results-toolbar-actions") !== null) {
          return;
        }
        onAutoSaveRef.current();
      }, 0);
    }
    root.addEventListener("focusout", handleFocusOut);
    return () => {
      root.removeEventListener("focusout", handleFocusOut);
    };
  }, []);

  const available = EDITABLE_ETS_COLUMNS.filter(
    (column) => !columns.includes(column) && !edit.draft.added.has(column),
  );

  return (
    <div
      className="results-fields results-fields-editing"
      data-results-fields
      data-results-fields-edit
      data-observation-number={observationNumber}
      ref={rootRef}
    >
      {edit.error !== null && (
        <p role="alert" className="results-field-edit-error">
          {edit.error}
        </p>
      )}
      <dl aria-label={`Fields of observation ${observationNumber}`}>
        {columns.map((column) => (
          <div className="results-field results-field-editing" key={column} data-ets-field={column}>
            <dt>{FIELD_LABELS[column]}</dt>
            <dd>
              <span className="results-field-edit-line">
                {isVocabColumn(column) ? (
                  <select
                    className={
                      columnInputValue(column) === ""
                        ? "results-field-input results-field-select results-field-select-empty"
                        : "results-field-input results-field-select"
                    }
                    aria-label={FIELD_LABELS[column]}
                    data-ets-column={column}
                    value={columnInputValue(column)}
                    onChange={(event) => setValue(column, event.target.value)}
                    disabled={edit.saving}
                  >
                    <option value="">Empty</option>
                    {columnInputValue(column) !== "" &&
                      !vocabOptions(column).includes(columnInputValue(column)) && (
                        <option value={columnInputValue(column)}>{columnInputValue(column)}</option>
                      )}
                    {vocabOptions(column).map((option) => (
                      <option key={option} value={option}>
                        {vocabOptionLabel(column, option)}
                      </option>
                    ))}
                  </select>
                ) : (
                  <input
                    type="text"
                    className="results-field-input"
                    aria-label={FIELD_LABELS[column]}
                    data-ets-column={column}
                    size={inputSize(columnInputValue(column))}
                    value={columnInputValue(column)}
                    onChange={(event) => setValue(column, event.target.value)}
                    disabled={edit.saving}
                  />
                )}
                {columnShowsRevert(column) && (
                  <span className="results-field-edit-actions">
                    <button
                      type="button"
                      className="results-field-revert-btn"
                      aria-label={`Revert ${FIELD_LABELS[column]}`}
                      title="Revert"
                      onClick={() => revertField(column)}
                      disabled={edit.saving}
                    >
                      <RevertIcon />
                    </button>
                  </span>
                )}
              </span>
              {warningsFor(column).map((code) => (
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
        {available.length > 0 && (
          <div className="results-field results-fields-add-field">
            <dt>Add field</dt>
            <dd>
              <select
                className="results-field-add-select"
                aria-label="Add field"
                data-ets-add-field
                defaultValue=""
                disabled={edit.saving}
                onChange={(event) => {
                  const { value } = event.target;
                  if (value === "") return;
                  addField(value as EtsColumn);
                  event.target.value = "";
                }}
              >
                <option value="">Choose…</option>
                {available.map((column) => (
                  <option key={column} value={column}>
                    {FIELD_LABELS[column]}
                  </option>
                ))}
              </select>
            </dd>
          </div>
        )}
      </dl>
    </div>
  );
}

function FieldRow({ field, onField }: { field: Field; onField?: (column: string) => void }) {
  const value =
    field.value === null ? (
      <span className="results-empty">Empty</span>
    ) : (
      <span className="results-field-value">{field.value}</span>
    );
  const warnings = field.codes.map((code) => <FieldWarning key={code} code={code} />);
  const clickable = onField !== undefined && field.value !== null && field.clickable;
  if (!clickable) {
    return (
      <div className="results-field">
        <dt>{field.label}</dt>
        <dd>
          {value}
          {warnings}
        </dd>
      </div>
    );
  }
  return (
    <div className="results-field">
      <dd>
        <button type="button" className="results-field-link" onClick={() => onField(field.column)}>
          <span className="results-field-name">{field.label}</span>
          {value}
          {warnings}
        </button>
      </dd>
    </div>
  );
}
