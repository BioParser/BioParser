import { Fragment, type KeyboardEvent } from "react";
import type { TableBlock, TableCell } from "../parserBlocks";

// How one cell looks and behaves. The grid lays the cells out. The caller decides the pick.
export type CellFace = {
  className?: string;
  tabIndex?: number;
  onClick?: () => void;
  onKeyDown?: (event: KeyboardEvent<HTMLTableCellElement>) => void;
};

export function TableGrid({
  block,
  rows,
  face,
}: {
  block: TableBlock;
  // Only these rows are shown, with a gap row where others are left out.
  rows?: number[];
  face?: (cell: TableCell) => CellFace;
}) {
  const cells = block.content.cells;
  const rowCount = Math.max(0, ...cells.map((cell) => cell.row + cell.rowspan));
  const columnCount = Math.max(0, ...cells.map((cell) => cell.column + cell.colspan));
  const shown = rowsInView(cells, rows, rowCount);
  const shownSet = new Set(shown);
  const covered = new Set<string>();
  const spanAt = new Map<string, number>();
  for (const cell of cells) {
    const coveredRows = rowsOf(cell).filter((row) => shownSet.has(row));
    if (coveredRows.length === 0) {
      continue;
    }
    spanAt.set(`${cell.row}:${cell.column}`, coveredRows.length);
    for (const row of coveredRows) {
      for (let column = cell.column; column < cell.column + cell.colspan; column++) {
        if (row !== cell.row || column !== cell.column) {
          covered.add(`${row}:${column}`);
        }
      }
    }
  }
  const byPosition = new Map(cells.map((cell) => [`${cell.row}:${cell.column}`, cell]));
  const measured = cells.filter((cell) => cell.bbox).length;
  return (
    <div className="insp-grid-wrap">
      <table className="insp-grid">
        <tbody>
          {shown.map((row, shownIndex) => {
            const previous = shown[shownIndex - 1];
            const gap = previous !== undefined && row - previous > 1 ? row - previous - 1 : 0;
            return (
              <Fragment key={row}>
                {gap > 0 && (
                  <tr>
                    <td className="insp-grid-gap" colSpan={columnCount}>
                      {gap === 1 ? "1 row not shown" : `${gap} rows not shown`}
                    </td>
                  </tr>
                )}
                <tr>
                  {Array.from({ length: columnCount }, (_, column) => {
                    const key = `${row}:${column}`;
                    if (covered.has(key)) {
                      return null;
                    }
                    const cell = byPosition.get(key);
                    if (cell === undefined) {
                      return <td key={key} className="insp-grid-empty" />;
                    }
                    const look = face?.(cell);
                    const className = [cell.bbox ? "" : "insp-cell-unmeasured", look?.className]
                      .filter(Boolean)
                      .join(" ");
                    return (
                      <td
                        key={key}
                        rowSpan={spanAt.get(key) ?? cell.rowspan}
                        colSpan={cell.colspan}
                        className={className || undefined}
                        tabIndex={look?.tabIndex}
                        onClick={look?.onClick}
                        onKeyDown={look?.onKeyDown}
                      >
                        {cell.text || "\u00a0"}
                      </td>
                    );
                  })}
                </tr>
              </Fragment>
            );
          })}
        </tbody>
      </table>
      {measured < cells.length && (
        <p className="insp-muted insp-small">
          Dashed cells have no position on the page
          {measured === 0 ? " (the parser did not measure any cell)." : "."}
        </p>
      )}
    </div>
  );
}

function rowsOf(cell: { row: number; rowspan: number }): number[] {
  return Array.from({ length: cell.rowspan }, (_, offset) => cell.row + offset);
}

// The rows to render. A span that covers a shown row brings its origin row in too, and every
// row between them, so the cell is drawn and its span stays one run of rows.
export function rowsInView(
  cells: { row: number; rowspan: number }[],
  rows: number[] | undefined,
  rowCount: number,
): number[] {
  const shown = new Set(rows ?? Array.from({ length: rowCount }, (_, index) => index));
  for (const cell of cells) {
    const covered = rowsOf(cell).filter((row) => shown.has(row));
    const last = covered.at(-1);
    if (last === undefined) {
      continue;
    }
    for (let row = cell.row; row <= last; row++) {
      shown.add(row);
    }
  }
  return [...shown].sort((a, b) => a - b);
}
