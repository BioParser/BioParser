import type { ParserArtifact, TextRange } from "../api/client";
import { boxesForRange } from "./glyphBoxes";

// Parser artifact shapes and geometry: block lookup, cited text, and boxes on the page.

export type Artifact = ParserArtifact;
export type Page = Artifact["pages"][number];
export type Block = Page["blocks"][number];
type Content = Block["content"];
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

export function placeOnPage(block: Block, evidence: TextRange): { boxes: Box[]; quality: Quality } {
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
