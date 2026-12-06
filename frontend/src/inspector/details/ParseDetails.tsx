import { useState } from "react";
import type { ParseProblem } from "../../api/client";
import { problemNotices } from "../messages";
import {
  type Artifact,
  type Block,
  isTableBlock,
  isTextBlock,
  type Page,
} from "../parserBlocks";
import type { Pick } from "../Overlays";
import { TableGrid } from "./TableGrid";
import { boxText, glyphSummary, nameOf, previewOf } from "./text";

export function ParseDetails({
  artifact,
  page,
  selected,
  onPick,
}: {
  artifact: Artifact;
  page: Page;
  selected: Pick | null;
  onPick: (pick: Pick | null) => void;
}) {
  const notices = problemNotices((artifact.problems ?? []) as ParseProblem[]);
  const block = page.blocks.find((item) => item.block_id === selected?.blockId);
  const unplaced = page.blocks.filter(
    (item) => isTextBlock(item) && (item.content.lines ?? []).length === 0,
  ).length;
  return (
    <div className="insp-details-body">
      <p className="insp-summary">
        <b>Page {page.page_number}</b> has {page.blocks.length} parsed blocks.
        {unplaced > 0 && ` ${unplaced} have no glyph positions.`}
      </p>
      {notices.map((notice) => (
        <p key={notice.code} role="status" className="insp-notice">
          {notice.text}
        </p>
      ))}
      <ul className="insp-blocklist" aria-label="Blocks on this page">
        {page.blocks.map((item) => (
          <li key={item.block_id}>
            <button
              type="button"
              aria-pressed={item.block_id === selected?.blockId}
              className={`insp-role-${item.role}`}
              onClick={() => onPick({ blockId: item.block_id, cell: null })}
            >
              <span className="insp-pill">{nameOf(item)}</span>
              <span className="insp-preview">{previewOf(item)}</span>
            </button>
          </li>
        ))}
      </ul>
      {block === undefined ? (
        <p className="insp-muted">Click a block on the page, or pick one from the list.</p>
      ) : (
        <BlockDetail
          block={block}
          pageNumber={page.page_number}
          selected={selected}
          onPick={onPick}
        />
      )}
      <details className="insp-tech">
        <summary>Technical details</summary>
        <dl className="insp-facts">
          <dt>Parser</dt>
          <dd>
            {artifact.parser.name} {artifact.parser.version}
          </dd>
          {block && (
            <>
              <dt>Block</dt>
              <dd>
                <code>{block.block_id}</code>
              </dd>
              <dt>Box</dt>
              <dd>{boxText(block)}</dd>
              <dt>Glyphs</dt>
              <dd>{glyphSummary(block)}</dd>
            </>
          )}
        </dl>
      </details>
    </div>
  );
}

function BlockDetail({
  block,
  pageNumber,
  selected,
  onPick,
}: {
  block: Block;
  pageNumber: number;
  selected: Pick | null;
  onPick: (pick: Pick | null) => void;
}) {
  const [full, setFull] = useState(false);
  return (
    <section className="insp-selected" aria-label="Selected block">
      <h3 className="insp-h3">
        {nameOf(block)}
        <span className="insp-muted"> on page {pageNumber}</span>
      </h3>
      {isTextBlock(block) ? (
        <>
          <p className="insp-text">
            {full || block.content.text.length < 500
              ? block.content.text
              : `${block.content.text.slice(0, 500)}…`}
          </p>
          {block.content.text.length >= 500 && (
            <button type="button" onClick={() => setFull(!full)}>
              {full ? "Show less" : "Show all"}
            </button>
          )}
        </>
      ) : isTableBlock(block) ? (
        <TableGrid
          block={block}
          face={(cell) => {
            const picked = selected?.cell?.row === cell.row && selected.cell.column === cell.column;
            return {
              className: ["insp-pickable", picked ? "insp-cell-picked" : ""]
                .filter(Boolean)
                .join(" "),
              tabIndex: 0,
              onClick: () => {
                if (!window.getSelection()?.toString()) {
                  onPick({ blockId: block.block_id, cell: { row: cell.row, column: cell.column } });
                }
              },
              onKeyDown: (event) => {
                if (event.key === "Enter") {
                  onPick({ blockId: block.block_id, cell: { row: cell.row, column: cell.column } });
                }
              },
            };
          }}
        />
      ) : null}
    </section>
  );
}
