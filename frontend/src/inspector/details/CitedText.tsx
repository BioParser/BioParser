import { type Field, fieldClass, isCellRange, piecesOf, type Target } from "../model";

const CONTEXT = 90;

export function CitedText({
  text,
  targets,
  readings,
  expanded,
  onToggle,
  active,
  onActive,
}: {
  text: string;
  targets: Target[];
  readings: Field[];
  expanded: boolean;
  onToggle: () => void;
  active: string | null;
  onActive: (field: string) => void;
}) {
  const ranges = targets
    .filter((target) => !isCellRange(target.evidence))
    .map((target) => ({
      start: target.evidence.start,
      end: target.evidence.end,
      field: target.field,
      passage: target.passage,
    }));
  const pieces = piecesOf(text, ranges, CONTEXT, expanded);
  const hidden = pieces.some((piece) => piece.kind === "gap");
  let offset = 0;
  return (
    <>
      {readings.map((field) => (
        <p key={field.key} className={`insp-reading ${fieldClass(field.key)}`}>
          Read as <b>{field.reading}</b>
        </p>
      ))}
      <blockquote className="insp-quote">
        {pieces.map((piece) => {
          const key = offset;
          offset += piece.kind === "text" ? piece.text.length : piece.characters;
          if (piece.kind === "gap") {
            return (
              <button key={key} type="button" className="insp-gap" onClick={onToggle}>
                … {piece.characters.toLocaleString()} more characters
              </button>
            );
          }
          if (piece.fields.length === 0) {
            return <span key={key}>{piece.text}</span>;
          }
          const field = piece.fields.includes(active ?? "")
            ? (active ?? "")
            : (piece.fields[0] ?? "");
          return (
            // biome-ignore lint/a11y/useKeyWithClickEvents: the legend chips are the keyboard path
            <mark
              key={key}
              className={`insp-mark insp-markable ${fieldClass(field)}${
                piece.token ? "" : " insp-mark-passage"
              }${active === field ? " insp-mark-active" : ""}`}
              onClick={() => {
                if (!window.getSelection()?.toString()) {
                  onActive(field);
                }
              }}
            >
              {piece.text}
            </mark>
          );
        })}
      </blockquote>
      {(hidden || expanded) && (
        <button type="button" onClick={onToggle}>
          {expanded ? "Show only the cited parts" : "Show the whole block"}
        </button>
      )}
    </>
  );
}
