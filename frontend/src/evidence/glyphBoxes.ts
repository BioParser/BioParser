import type { components } from "../api/schema";

type Schemas = components["schemas"];
export type TextLine = Schemas["TextLine"];
type BoundingBox = Schemas["BoundingBox"];

// One box per line that the half-open range [start, end) touches, from the inked glyph
// edges inside the range. A sideways line uses each character's own vertical band. A line
// whose characters in the range have no ink (a space, a dropped hyphen, MinerU's ^{ and }
// markers) gives no box. Indexes are code points into the block text, like the evidence
// ranges. This is boxes_for_range in src/bioparser/parser/models.py.
export function boxesForRange(
  lines: readonly TextLine[],
  start: number,
  end: number,
): BoundingBox[] {
  if (end <= start) {
    return [];
  }
  const boxes: BoundingBox[] = [];
  for (const line of lines) {
    const lo = Math.max(start, line.start);
    const hi = Math.min(end, line.end);
    if (lo >= hi) {
      continue;
    }
    const offset = lo - line.start;
    const count = hi - lo;
    const lefts: number[] = [];
    const rights: number[] = [];
    const tops: number[] = [];
    const bottoms: number[] = [];
    for (let index = 0; index < count; index++) {
      const x0 = line.x0[offset + index];
      const x1 = line.x1[offset + index];
      if (x0 == null || x1 == null) {
        continue;
      }
      let top = line.y0;
      let bottom = line.y1;
      if (line.glyph_y0 != null && line.glyph_y1 != null) {
        const glyphTop = line.glyph_y0[offset + index];
        const glyphBottom = line.glyph_y1[offset + index];
        if (glyphTop != null && glyphBottom != null) {
          top = glyphTop;
          bottom = glyphBottom;
        }
      }
      lefts.push(x0);
      rights.push(x1);
      tops.push(top);
      bottoms.push(bottom);
    }
    if (lefts.length === 0) {
      continue;
    }
    boxes.push({
      x0: Math.min(...lefts),
      y0: Math.min(...tops),
      x1: Math.max(...rights),
      y1: Math.max(...bottoms),
    });
  }
  return boxes;
}
