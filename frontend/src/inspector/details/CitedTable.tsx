import { fieldClass, type Target } from "../observation";
import { isCellRange, type TableBlock } from "../parserBlocks";
import { TableGrid } from "./TableGrid";

export function CitedTable({
  block,
  targets,
  expanded,
  onToggle,
  active,
  onActive,
}: {
  block: TableBlock;
  targets: Target[];
  expanded: boolean;
  onToggle: () => void;
  active: string | null;
  onActive: (field: string) => void;
}) {
  const highlight = new Map<string, string[]>();
  const cited = new Set<number>();
  for (const target of targets) {
    if (isCellRange(target.evidence)) {
      const key = `${target.evidence.row}:${target.evidence.column}`;
      highlight.set(key, [...(highlight.get(key) ?? []), target.field]);
      cited.add(target.evidence.row);
    }
  }
  const total = Math.max(0, ...block.content.cells.map((cell) => cell.row + 1));
  const near = new Set<number>();
  for (const row of cited) {
    for (const around of [row - 1, row, row + 1]) {
      if (around >= 0 && around < total) {
        near.add(around);
      }
    }
  }
  const rows = expanded ? undefined : [...near].sort((a, b) => a - b);
  return (
    <>
      <TableGrid
        block={block}
        rows={rows}
        face={(cell) => {
          const fields = highlight.get(`${cell.row}:${cell.column}`);
          if (fields === undefined) {
            return {};
          }
          const field = fields[0] ?? "";
          return {
            className: [
              `insp-cited ${fieldClass(field)}`,
              active !== null && fields.includes(active) ? "insp-cited-active" : "",
              "insp-pickable",
            ]
              .filter(Boolean)
              .join(" "),
            onClick: () => {
              if (!window.getSelection()?.toString()) {
                onActive(field);
              }
            },
          };
        }}
      />
      {total > near.size && (
        <button type="button" onClick={onToggle}>
          {expanded ? "Show only the cited rows" : "Show the whole table"}
        </button>
      )}
    </>
  );
}
