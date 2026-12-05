import { flagsRow, warningText } from "./warnings";

// A small drawn mark. The warning uses a flag, the informational note uses an info sign.
// Both take the text color of the line they sit in.
function Mark({ kind }: { kind: "flag" | "info" }) {
  return (
    <svg className="results-mark" viewBox="0 0 16 16" aria-hidden="true">
      {kind === "flag" ? (
        <>
          <path d="M3.25 1.75v12.5" fill="none" stroke="currentColor" strokeWidth="1.5" />
          <path d="M3.25 2.5h9.1L9.7 6.05l2.65 3.55H3.25z" fill="currentColor" />
        </>
      ) : (
        <>
          <circle cx="8" cy="8" r="6.25" fill="none" stroke="currentColor" strokeWidth="1.5" />
          <circle cx="8" cy="4.7" r="0.9" fill="currentColor" />
          <path
            d="M8 7.15v4.35"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.5"
            strokeLinecap="round"
          />
        </>
      )}
    </svg>
  );
}

// How many warnings the row has, as text. Each warning is explained in the row's field list,
// next to the field it names. A row with only informational codes is not flagged: the cell
// counts them, the same way a warning does.
export function Flag({ codes, flagged }: { codes: string[]; flagged: boolean }) {
  if (codes.length === 0) {
    return <span className="results-empty">None</span>;
  }
  if (!flagged) {
    return (
      <span className="results-info">
        <Mark kind="info" />
        {codes.length === 1 ? "1 notice" : `${codes.length} notices`}
      </span>
    );
  }
  return (
    <span className="results-flag">
      <Mark kind="flag" />
      {codes.length === 1 ? "1 warning" : `${codes.length} warnings`}
    </span>
  );
}

// A warning's explanation. A code that flags the row has the flag mark. An informational code
// has the info mark and stays grey. The code itself is in the CSV and the JSON; here it shows
// only for a code the UI cannot explain yet.
export function FieldWarning({ code }: { code: string }) {
  const flagged = flagsRow(code);
  const text = warningText(code);
  return (
    <span className={flagged ? "results-field-warning" : "results-field-warning results-note"}>
      <Mark kind={flagged ? "flag" : "info"} />
      {text ?? <code className="results-field-code">{code}</code>}
    </span>
  );
}
