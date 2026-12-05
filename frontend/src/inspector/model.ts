import type { Observation, ParserArtifact, TextRange } from "../api/client";
import { ETS_COLUMNS } from "../results/etsColumns";
import { type EtsColumn, FIELD_LABELS } from "../results/fieldLabels";
import { boxesForRange } from "./glyphBoxes";

// The parts of the parser artifact the inspector reads, and what an observation's evidence
// resolves to on the page.

export type Artifact = ParserArtifact;
export type Page = Artifact["pages"][number];
export type Block = Page["blocks"][number];
type Content = Block["content"];
// The block's content is the discriminant. A table block is what a cell grid can take.
export type TextBlock = Omit<Block, "content"> & { content: Extract<Content, { type: "text" }> };
export type TableBlock = Omit<Block, "content"> & { content: Extract<Content, { type: "table" }> };
export type TableCell = TableBlock["content"]["cells"][number];

export function isTextBlock(block: Block): block is TextBlock {
  return block.content.type === "text";
}

export function isTableBlock(block: Block): block is TableBlock {
  return block.content.type === "table";
}
export type Box = {
  x0: number;
  y0: number;
  x1: number;
  y1: number;
};

// A cell range is a text range with a row and a column. The generated TextRange is that shape.
export function isCellRange(
  range: TextRange,
): range is TextRange & { row: number; column: number } {
  return range.row != null && range.column != null;
}

export type IndexedBlock = {
  block: Block;
  pageNumber: number;
};

export function indexBlocks(artifact: Artifact): Map<string, IndexedBlock> {
  const blocks = new Map<string, IndexedBlock>();
  for (const page of artifact.pages) {
    for (const block of page.blocks) {
      if (!blocks.has(block.block_id)) {
        blocks.set(block.block_id, { block, pageNumber: page.page_number });
      }
    }
  }
  return blocks;
}

export function cellOf(block: Block, row: number, column: number) {
  if (block.content.type !== "table") {
    return undefined;
  }
  return block.content.cells.find((cell) => cell.row === row && cell.column === column);
}

// How well a citation could be placed on the page, best first.
export type Quality = "glyph" | "cell" | "block" | "none";

export const QUALITY_NOTE: Record<Quality, string> = {
  glyph: "Boxed from the glyph positions.",
  cell: "The parser has no exact positions for this text, so the whole table cell is boxed.",
  block: "The parser has no exact positions for this text, so the whole block is boxed.",
  none: "The parser gave this text no position, so it cannot be shown on the page.",
};

const ROLE_LABELS: Record<string, string> = {
  title: "Title",
  heading: "Heading",
  body: "Paragraph",
  list: "List",
  caption: "Caption",
  footnote: "Footnote",
  header: "Page header",
  footer: "Page footer",
  reference: "Reference",
};

export function roleLabel(block: Block): string {
  return ROLE_LABELS[block.role] ?? block.role;
}

export type Target = {
  field: string;
  // True when this box is the wider passage a value was read from, not the printed token.
  passage: boolean;
  blockId: string;
  pageNumber: number;
  evidence: TextRange;
  text: string;
  boxes: Box[];
  quality: Quality;
};

export type Field = {
  key: string;
  label: string;
  // The value read from the printed text. Absent when the printed token is the value.
  reading?: string;
};

const LABELS: Record<string, string> = FIELD_LABELS;

// Observation stores these under their model names. The results table uses the ETS names.
const COLUMN_OF = {
  taxonClass: "class",
  measurementValueMin: "measurementValue_min",
  measurementValueMax: "measurementValue_max",
} as const satisfies Partial<Record<keyof Observation, EtsColumn>>;

function columnKey(key: string): string {
  return key in COLUMN_OF ? COLUMN_OF[key as keyof typeof COLUMN_OF] : key;
}

export function fieldLabel(key: string): string {
  return LABELS[key as EtsColumn] ?? key;
}

// A color class per field. Fields without a color of their own share the last one.
export function fieldClass(key: string): string {
  switch (key) {
    case "verbatimTraitValue":
      return "insp-f-value";
    case "verbatimTraitUnit":
      return "insp-f-unit";
    case "verbatimTraitName":
      return "insp-f-trait";
    case "verbatimScientificName":
    case "genus":
      return "insp-f-taxon";
    default:
      return "insp-f-other";
  }
}

// One run of text drawn on the page. A passage is the wider text a value was read from.
type Mark = {
  evidence: TextRange[];
  text: string;
  passage: boolean;
};

// What one observation field cites. A citation is the printed token. An interpretation is a
// reading of a passage. A correction keeps both, and the passage is drawn behind the token.
type Cited = {
  marks: Mark[];
  reading?: string;
  corrected: boolean;
};

function citedBy(value: unknown): Cited | null {
  if (typeof value !== "object" || value === null || !("kind" in value)) {
    return null;
  }
  const item = value as {
    kind: string;
    text?: string;
    value?: string;
    evidence?: TextRange[];
    citation?: { text: string; evidence: TextRange[] };
    passage?: { text: string; evidence: TextRange[] };
    interpretation?: { value: string; passage: { text: string; evidence: TextRange[] } };
  };
  if (item.kind === "citation" && item.evidence) {
    return {
      marks: [{ evidence: item.evidence, text: item.text ?? "", passage: false }],
      corrected: false,
    };
  }
  if (item.kind === "correction" && item.citation && item.interpretation?.passage) {
    return {
      marks: [
        { evidence: item.citation.evidence, text: item.citation.text, passage: false },
        {
          evidence: item.interpretation.passage.evidence,
          text: item.interpretation.passage.text,
          passage: true,
        },
      ],
      reading: item.interpretation.value,
      corrected: true,
    };
  }
  if (item.kind === "interpretation" && item.passage) {
    return {
      marks: [{ evidence: item.passage.evidence, text: item.passage.text, passage: true }],
      reading: item.value,
      corrected: false,
    };
  }
  return null;
}

export function resolveObservation(
  observation: Observation,
  blocks: ReadonlyMap<string, IndexedBlock>,
): { fields: Field[]; targets: Target[] } {
  const entries = Object.entries(observation).filter(([, value]) => value != null);
  entries.sort(([a], [b]) => etsRank(a) - etsRank(b) || a.localeCompare(b));
  const fields: Field[] = [];
  const targets: Target[] = [];
  for (const [key, value] of entries) {
    const cited = citedBy(value);
    if (cited === null) {
      continue;
    }
    const column = columnKey(key);
    fields.push({
      key: column,
      label: cited.corrected ? `${fieldLabel(column)} (corrected)` : fieldLabel(column),
      reading: cited.reading,
    });
    const spans = cited.marks.flatMap((mark) =>
      mark.evidence.map((evidence) => ({ evidence, passage: mark.passage, text: mark.text })),
    );
    for (const span of spans) {
      const found = blocks.get(span.evidence.block_id);
      if (found === undefined) {
        continue;
      }
      targets.push({
        field: column,
        passage: span.passage,
        blockId: span.evidence.block_id,
        pageNumber: found.pageNumber,
        evidence: span.evidence,
        text: sliceOf(found.block, span.evidence) ?? span.text,
        ...placeOnPage(found.block, span.evidence),
      });
    }
  }
  // traitCode stays as the extractor field. Mapping it to traitName is not supported yet.
  const shown = fields.filter((field) => etsRank(field.key) < ETS_COLUMNS.length);
  shown.sort((a, b) => etsRank(a.key) - etsRank(b.key));
  const keys = new Set(shown.map((field) => field.key));
  return { fields: shown, targets: targets.filter((target) => keys.has(target.field)) };
}

function etsRank(key: string): number {
  const index = ETS_COLUMNS.indexOf(columnKey(key) as EtsColumn);
  return index === -1 ? ETS_COLUMNS.length : index;
}

// Indexes are code points, like the artifact's ranges.
export function sliceOf(block: Block, evidence: TextRange): string | null {
  const text = textOf(block, evidence);
  return text === null ? null : Array.from(text).slice(evidence.start, evidence.end).join("");
}

function textOf(block: Block, evidence: TextRange): string | null {
  if (isCellRange(evidence)) {
    return cellOf(block, evidence.row, evidence.column)?.text ?? null;
  }
  return block.content.type === "text" ? block.content.text : null;
}

function placeOnPage(block: Block, evidence: TextRange): { boxes: Box[]; quality: Quality } {
  if (isCellRange(evidence)) {
    const cell = cellOf(block, evidence.row, evidence.column);
    const glyphs = boxesForRange(cell?.lines ?? [], evidence.start, evidence.end);
    if (glyphs.length > 0) {
      return { boxes: glyphs, quality: "glyph" };
    }
    if (cell?.bbox) {
      return { boxes: [cell.bbox], quality: "cell" };
    }
  } else if (block.content.type === "text") {
    const glyphs = boxesForRange(block.content.lines ?? [], evidence.start, evidence.end);
    if (glyphs.length > 0) {
      return { boxes: glyphs, quality: "glyph" };
    }
  }
  return block.bbox ? { boxes: [block.bbox], quality: "block" } : { boxes: [], quality: "none" };
}

// A run of a block's text, or the number of characters left out between two runs.
export type Piece =
  | { kind: "text"; text: string; fields: string[]; token: boolean }
  | { kind: "gap"; characters: number };

// The text of a block as pieces: the characters near a marked range, marked with the fields
// that cite them, and a gap for the rest, the way a diff hides unchanged lines.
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
