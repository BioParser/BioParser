import type { Observation, ParserArtifact } from "../api/client";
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
export interface Box {
  x0: number;
  y0: number;
  x1: number;
  y1: number;
}

// An evidence range. A cell range names a table cell. The generated API types do not have it
// yet (the backend has CellRange, the frontend schema is not regenerated).
export interface Evidence {
  block_id: string;
  start: number;
  end: number;
  kind?: "cell";
  row?: number;
  column?: number;
}

export interface IndexedBlock {
  block: Block;
  pageNumber: number;
}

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

export interface Target {
  field: string;
  // The narrow printed token, or the wider passage an interpretation was read from.
  passage: boolean;
  blockId: string;
  pageNumber: number;
  evidence: Evidence;
  text: string;
  boxes: Box[];
  quality: Quality;
}

export interface Field {
  key: string;
  label: string;
  passage: boolean;
  // The value an interpretation read. A correction also keeps the printed token.
  reading?: string;
  printed?: string;
}

const LABELS: Record<string, string> = FIELD_LABELS;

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

interface Cited {
  evidence: Evidence[];
  text: string;
  passage: boolean;
  reading?: string;
  printed?: string;
  // A correction's wider passage, drawn faintly behind the printed token.
  passageEvidence?: Evidence[];
}

// The citation a field holds: a citation, the narrow citation of a correction, or the passage
// of an interpretation.
function citedBy(value: unknown): Cited | null {
  if (typeof value !== "object" || value === null || !("kind" in value)) {
    return null;
  }
  const item = value as {
    kind: string;
    text?: string;
    value?: string;
    evidence?: Evidence[];
    citation?: { text: string; evidence: Evidence[] };
    passage?: { text: string; evidence: Evidence[] };
    interpretation?: { value: string; passage: { text: string; evidence: Evidence[] } };
  };
  if (item.kind === "citation" && item.evidence) {
    return { evidence: item.evidence, text: item.text ?? "", passage: false };
  }
  if (item.kind === "correction" && item.citation && item.interpretation?.passage) {
    return {
      evidence: item.citation.evidence,
      text: item.citation.text,
      passage: false,
      reading: item.interpretation.value,
      printed: item.citation.text,
      passageEvidence: item.interpretation.passage.evidence,
    };
  }
  if (item.kind === "interpretation" && item.passage) {
    return {
      evidence: item.passage.evidence,
      text: item.passage.text,
      passage: true,
      reading: item.value,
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
    fields.push({
      key,
      label: cited.printed ? `${fieldLabel(key)} (corrected)` : fieldLabel(key),
      passage: cited.passage,
      reading: cited.reading,
      printed: cited.printed,
    });
    const spans = [
      ...cited.evidence.map((evidence) => ({ evidence, passage: cited.passage })),
      ...(cited.passageEvidence ?? []).map((evidence) => ({ evidence, passage: true })),
    ];
    for (const span of spans) {
      const found = blocks.get(span.evidence.block_id);
      if (found === undefined) {
        continue;
      }
      targets.push({
        field: key,
        passage: span.passage,
        blockId: span.evidence.block_id,
        pageNumber: found.pageNumber,
        evidence: span.evidence,
        text: sliceOf(found.block, span.evidence) ?? cited.text,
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
  const index = ETS_COLUMNS.indexOf(key as EtsColumn);
  return index === -1 ? ETS_COLUMNS.length : index;
}

// Indexes are code points, like the artifact's ranges.
export function sliceOf(block: Block, evidence: Evidence): string | null {
  const text = textOf(block, evidence);
  return text === null ? null : Array.from(text).slice(evidence.start, evidence.end).join("");
}

function textOf(block: Block, evidence: Evidence): string | null {
  if (evidence.kind === "cell") {
    return cellOf(block, evidence.row ?? -1, evidence.column ?? -1)?.text ?? null;
  }
  return block.content.type === "text" ? block.content.text : null;
}

function placeOnPage(block: Block, evidence: Evidence): { boxes: Box[]; quality: Quality } {
  if (evidence.kind === "cell") {
    const cell = cellOf(block, evidence.row ?? -1, evidence.column ?? -1);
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
