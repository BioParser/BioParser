import type { Block } from "../model";
import { roleLabel } from "../model";

export function nameOf(block: Block): string {
  return block.content.type === "table" ? "Table" : roleLabel(block);
}

export function previewOf(block: Block): string {
  if (block.content.type === "text") {
    const text = block.content.text.replace(/\s+/g, " ").trim();
    return text.length > 90 ? `${text.slice(0, 90)}…` : text;
  }
  const first = block.content.cells.find((cell) => cell.text.trim() !== "");
  return first ? `${block.content.cells.length} cells, starting “${first.text}”` : "Empty";
}

export function glyphSummary(block: Block): string {
  if (block.content.type !== "text") {
    const measured = block.content.cells.filter((cell) => cell.bbox).length;
    return `${measured} of ${block.content.cells.length} cells measured`;
  }
  const lines = block.content.lines ?? [];
  if (lines.length === 0) {
    return "no glyph positions";
  }
  const edged = lines.reduce(
    (count, line) => count + line.x0.filter((edge) => edge !== null).length,
    0,
  );
  return `${lines.length} lines, ${edged} glyph positions`;
}

export function boxText(block: Block): string {
  if (!block.bbox) {
    return "none";
  }
  const { x0, y0, x1, y1 } = block.bbox;
  return `${x0.toFixed(3)}, ${y0.toFixed(3)} to ${x1.toFixed(3)}, ${y1.toFixed(3)}`;
}
