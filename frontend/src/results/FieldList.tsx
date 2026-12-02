import type { Field } from "./fields";
import { FieldWarning } from "./ResultMarks";

// The fields of one observation, in ETS column order. A field that a warning names shows the
// warning next to its value. Codes that name none of the fields come last, so every code of
// the row is explained here.
export function FieldList({
  fields,
  otherCodes,
  observationNumber,
  onField,
}: {
  fields: Field[];
  otherCodes: string[];
  observationNumber: number;
  onField?: (column: string) => void;
}) {
  return (
    <div className="results-fields">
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

// Columns the evidence view cannot point at. They stay plain text.
const NO_EVIDENCE = new Set(["measurementID", "references", "traitID", "taxonID"]);

function FieldRow({ field, onField }: { field: Field; onField?: (column: string) => void }) {
  const value =
    field.value === null ? (
      <span className="results-empty">Empty</span>
    ) : (
      <span className="results-field-value">{field.value}</span>
    );
  const warnings = field.codes.map((code) => <FieldWarning key={code} code={code} />);
  const clickable = onField !== undefined && field.value !== null && !NO_EVIDENCE.has(field.column);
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
