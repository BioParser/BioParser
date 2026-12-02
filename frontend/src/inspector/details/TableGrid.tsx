import { Fragment, type KeyboardEvent } from "react";
import type { TableBlock, TableCell } from "../model";

// How one cell looks and behaves. The grid lays the cells out. The caller decides the pick.
export interface CellFace {
  className?: string;
  tabIndex?: number;
  onClick?: () => void;
  onKeyDown?: (event: KeyboardEvent<HTMLTableCellElement>) => void;
}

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
  const covered = new Set<string>();
  for (const cell of cells) {
    for (let r = 0; r < cell.rowspan; r++) {
      for (let c = 0; c < cell.colspan; c++) {
        if (r > 0 || c > 0) {
          covered.add(`${cell.row + r}:${cell.column + c}`);
        }
      }
    }
  }
  const byPosition = new Map(cells.map((cell) => [`${cell.row}:${cell.column}`, cell]));
  const shown = rows ?? Array.from({ length: rowCount }, (_, index) => index);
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
                        rowSpan={cell.rowspan}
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
