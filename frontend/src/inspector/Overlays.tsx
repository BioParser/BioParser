import { type CSSProperties, type MouseEvent, memo } from "react";
import { fieldClass, fieldLabel, type Target } from "./observation";
import type { Block, Box, Page } from "./parserBlocks";

// What is drawn over the PDF page, in percentages of the page.

export type ParseToggles = {
  blocks: boolean;
  glyphs: boolean;
  cells: boolean;
  order: boolean;
  labels: boolean;
};

export const DEFAULT_TOGGLES: ParseToggles = {
  blocks: true,
  glyphs: false,
  cells: false,
  order: true,
  labels: true,
};

export type Pick = {
  blockId: string;
  cell: { row: number; column: number } | null;
};

// A box from the parser is a fraction of the page with the origin at the top left, so it
// becomes percentages of the drawn page and stays aligned at any width without redrawing.
function outlineStyle(bbox: Box): CSSProperties {
  return {
    left: percent(bbox.x0),
    top: percent(bbox.y0),
    width: percent(bbox.x1 - bbox.x0),
    height: percent(bbox.y1 - bbox.y0),
  };
}

// Rounded so 0.3 - 0.25 reads 5%, not 4.999999999999999%. 0.0001% is far below a pixel.
function percent(fraction: number): string {
  return `${Number((fraction * 100).toFixed(4))}%`;
}

function area(box: Box): number {
  return (box.x1 - box.x0) * (box.y1 - box.y0);
}

function contains(box: Box, x: number, y: number): boolean {
  return x >= box.x0 && x <= box.x1 && y >= box.y0 && y <= box.y1;
}

// The block under a point, the smallest when they overlap, and the table cell in it.
export function pickAt(page: Page, x: number, y: number, cells: boolean): Pick | null {
  let best: Block | null = null;
  for (const block of page.blocks) {
    if (block.bbox && contains(block.bbox, x, y)) {
      if (best === null || area(block.bbox) < area(best.bbox as Box)) {
        best = block;
      }
    }
  }
  if (best === null) {
    return null;
  }
  if (cells && best.content.type === "table") {
    const cell = best.content.cells.find((item) => item.bbox && contains(item.bbox, x, y));
    if (cell) {
      return { blockId: best.block_id, cell: { row: cell.row, column: cell.column } };
    }
  }
  return { blockId: best.block_id, cell: null };
}

export function ParseOverlay({
  page,
  toggles,
  selected,
  onPick,
}: {
  page: Page;
  toggles: ParseToggles;
  selected: Pick | null;
  onPick: (pick: Pick | null) => void;
}) {
  function handleClick(event: MouseEvent<HTMLDivElement>) {
    const rect = event.currentTarget.getBoundingClientRect();
    const x = (event.clientX - rect.left) / rect.width;
    const y = (event.clientY - rect.top) / rect.height;
    onPick(pickAt(page, x, y, toggles.cells));
  }
  return (
    <>
      <svg
        className="insp-svg"
        viewBox="0 0 1 1"
        preserveAspectRatio="none"
        aria-hidden="true"
        focusable="false"
      >
        {toggles.glyphs && <PageGlyphPath page={page} />}
        {toggles.cells &&
          page.blocks.map((block) =>
            block.content.type === "table"
              ? block.content.cells.map((cell) =>
                  cell.bbox ? (
                    <rect
                      key={`${block.block_id}-${cell.row}-${cell.column}`}
                      className={
                        selected?.blockId === block.block_id &&
                        selected.cell?.row === cell.row &&
                        selected.cell.column === cell.column
                          ? "insp-cell insp-cell-selected"
                          : "insp-cell"
                      }
                      x={cell.bbox.x0}
                      y={cell.bbox.y0}
                      width={cell.bbox.x1 - cell.bbox.x0}
                      height={cell.bbox.y1 - cell.bbox.y0}
                      vectorEffect="non-scaling-stroke"
                    />
                  ) : null,
                )
              : null,
          )}
      </svg>
      {toggles.blocks &&
        page.blocks.map((block) =>
          block.bbox ? (
            <div
              key={block.block_id}
              className={`insp-block insp-role-${block.role}${
                selected?.blockId === block.block_id ? " insp-block-selected" : ""
              }`}
              style={outlineStyle(block.bbox)}
              data-block-id={block.block_id}
            >
              {(toggles.order || toggles.labels) && (
                <span className="insp-block-tag">
                  {toggles.order && <b>{block.order}</b>}
                  {toggles.labels && ` ${block.role}`}
                </span>
              )}
            </div>
          ) : null,
        )}
      {/* biome-ignore lint/a11y/useKeyWithClickEvents: the block list beside the page is the keyboard path */}
      {/* biome-ignore lint/a11y/noStaticElementInteractions: picks the block under the pointer */}
      <div className="insp-pick" onClick={handleClick} />
    </>
  );
}

// Build one compound SVG path for every glyph box on the page so dense pages mount
// a single <path> element instead of thousands of <rect> DOM nodes.
export function glyphPathData(page: Page): string {
  const segments: string[] = [];
  for (const block of page.blocks) {
    const lines =
      block.content.type === "text"
        ? (block.content.lines ?? [])
        : block.content.cells.flatMap((cell) => cell.lines ?? []);
    for (const line of lines) {
      for (let i = 0; i < line.x0.length; i++) {
        const x0 = line.x0[i];
        const x1 = line.x1[i];
        if (x0 == null || x1 == null) {
          continue;
        }
        const y0 = line.glyph_y0?.[i] ?? line.y0;
        const y1 = line.glyph_y1?.[i] ?? line.y1;
        if (
          !Number.isFinite(x0) ||
          !Number.isFinite(x1) ||
          !Number.isFinite(y0) ||
          !Number.isFinite(y1) ||
          x1 <= x0 ||
          y1 <= y0
        ) {
          continue;
        }
        segments.push(`M${x0} ${y0}H${x1}V${y1}H${x0}Z`);
      }
    }
  }
  return segments.join("");
}

// Memoized on `page` so selection clicks never recompute or diff glyph geometry.
const PageGlyphPath = memo(function PageGlyphPath({ page }: { page: Page }) {
  const d = glyphPathData(page);
  if (!d) {
    return null;
  }
  return <path className="insp-glyph" d={d} vectorEffect="non-scaling-stroke" />;
});

// The boxes of one observation on this page. A box that is a fallback has a dashed edge.
export function EvidenceOverlay({
  targets,
  page,
  active,
  onActive,
}: {
  targets: Target[];
  page: number;
  // The field the reader has picked. Its boxes stand out and the others fade.
  active: string | null;
  onActive: (field: string) => void;
}) {
  // A block fallback is the whole block. Several citations in one table share that box, so it
  // is drawn once per field.
  const seenFallback = new Set<string>();
  const drawn = targets
    .filter((target) => target.pageNumber === page)
    .filter((target) => {
      if (target.quality !== "block") {
        return true;
      }
      const key = `${target.field}:${target.blockId}`;
      if (seenFallback.has(key)) {
        return false;
      }
      seenFallback.add(key);
      return true;
    })
    .sort((a, b) => Number(b.passage) - Number(a.passage));
  return (
    <>
      {drawn.flatMap((target, targetIndex) =>
        target.boxes.map((box, boxIndex) => (
          // biome-ignore lint/a11y/useKeyWithClickEvents: the legend chips are the keyboard path
          // biome-ignore lint/a11y/noStaticElementInteractions: a box picks its field
          <div
            // biome-ignore lint/suspicious/noArrayIndexKey: the boxes never reorder.
            key={`${targetIndex}-${boxIndex}`}
            className={`insp-hit ${fieldClass(target.field)} insp-q-${target.quality}${
              target.passage ? " insp-passage" : ""
            }${active === target.field ? " insp-hit-active" : active ? " insp-hit-dim" : ""}`}
            onClick={() => onActive(target.field)}
            title={fieldLabel(target.field)}
            style={outlineStyle(box)}
            data-field={target.field}
            data-quality={target.quality}
          />
        )),
      )}
    </>
  );
}
