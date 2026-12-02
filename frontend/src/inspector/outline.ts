import type { CSSProperties } from "react";
import type { Box } from "./model";

// A box from the parser is a fraction of the page with the origin at the top left, so it
// becomes percentages of the drawn page and stays aligned at any width without redrawing.
export function outlineStyle(bbox: Box): CSSProperties {
  return {
    left: percent(bbox.x0),
    top: percent(bbox.y0),
    width: percent(bbox.x1 - bbox.x0),
    height: percent(bbox.y1 - bbox.y0),
  };
}

// Rounded so 0.3 - 0.25 reads 5%, not 4.999999999999999%; 0.0001% is far below a pixel.
function percent(fraction: number): string {
  return `${Number((fraction * 100).toFixed(4))}%`;
}
