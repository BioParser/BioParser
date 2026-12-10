import { type Field, fieldClass, type Target } from "../observation";
import { isCellRange } from "../parserBlocks";

const CONTEXT = 90;

export type Piece =
  | { kind: "text"; text: string; fields: string[]; token: boolean }
  | { kind: "gap"; characters: number };

// Collapse uncited text in a block quote, and mark the cited runs.
export function piecesOf(
  text: string,
  ranges: { start: number; end: number; field: string; passage?: boolean }[],
  context: number,
  expanded: boolean,
): Piece[] {
  const chars = Array.from(text);
  const marks: string[][] = chars.map(() => []);
  const tokenAt: boolean[] = chars.map(() => false);
  const visible: boolean[] = chars.map(() => expanded);
  for (const range of ranges) {
    for (let i = range.start; i < Math.min(range.end, chars.length); i++) {
      marks[i]?.push(range.field);
      if (!range.passage) {
        tokenAt[i] = true;
      }
    }
    for (
      let i = Math.max(0, range.start - context);
      i < Math.min(chars.length, range.end + context);
      i++
    ) {
      visible[i] = true;
    }
  }
  const pieces: Piece[] = [];
  let i = 0;
  while (i < chars.length) {
    if (!visible[i]) {
      let j = i;
      while (j < chars.length && !visible[j]) {
        j++;
      }
      pieces.push({ kind: "gap", characters: j - i });
      i = j;
      continue;
    }
    const key = `${marks[i]?.join(",") ?? ""}:${tokenAt[i] ? "t" : "p"}`;
    let j = i;
    while (
      j < chars.length &&
      visible[j] &&
      `${marks[j]?.join(",") ?? ""}:${tokenAt[j] ? "t" : "p"}` === key
    ) {
      j++;
    }
    pieces.push({
      kind: "text",
      text: chars.slice(i, j).join(""),
      fields: marks[i] ?? [],
      token: tokenAt[i] ?? false,
    });
    i = j;
  }
  return pieces;
}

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
