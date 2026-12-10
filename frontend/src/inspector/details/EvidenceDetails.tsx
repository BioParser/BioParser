import { useState } from "react";
import { type Field, fieldClass, type Target } from "../observation";
import {
  type IndexedBlock,
  isTableBlock,
  isTextBlock,
  QUALITY_NOTE,
  type Quality,
} from "../parserBlocks";
import { CitedTable } from "./CitedTable";
import { CitedText } from "./CitedText";
import { nameOf } from "./text";

export function EvidenceDetails({
  fields,
  targets,
  blocks,
  page,
  onJump,
  active,
  onActive,
}: {
  fields: Field[];
  targets: Target[];
  blocks: ReadonlyMap<string, IndexedBlock>;
  page: number;
  onJump: (page: number) => void;
  // The field the reader has picked, here or on the page. Pass true from the legend to toggle.
  active: string | null;
  onActive: (field: string, toggle?: boolean) => void;
}) {
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(new Set());
  function toggle(blockId: string) {
    setExpanded((open) => {
      const next = new Set(open);
      if (!next.delete(blockId)) {
        next.add(blockId);
      }
      return next;
    });
  }
  const blockIds = [...new Set(targets.map((target) => target.blockId))];
  const pages = [...new Set(targets.map((target) => target.pageNumber))].sort((a, b) => a - b);
  // One note per kind of fallback, naming the fields it affects.
  const fallbacks = new Map<Quality, string[]>();
  for (const target of targets) {
    if (target.quality !== "glyph") {
      const label = fields.find((item) => item.key === target.field)?.label ?? target.field;
      const names = fallbacks.get(target.quality) ?? [];
      if (!names.includes(label)) {
        names.push(label);
      }
      fallbacks.set(target.quality, names);
    }
  }
  return (
    <div className="insp-details-body">
      <ul className="insp-legend" aria-label="Fields of this observation">
        {fields.map((field) => {
          const own = targets.find((target) => target.field === field.key);
          const text = own?.text ?? "";
          return (
            <li key={field.key} className={fieldClass(field.key)}>
              <button
                type="button"
                className="insp-legend-button"
                aria-pressed={active === field.key}
                title="Show this field on the page"
                onClick={() => onActive(field.key, true)}
              >
                <span className="insp-legend-label">{field.label}</span>
                <mark className="insp-mark">
                  {(field.reading ?? text).length > 48
                    ? `${(field.reading ?? text).slice(0, 48)}…`
                    : (field.reading ?? text)}
                </mark>
              </button>
            </li>
          );
        })}
      </ul>
      {pages.length > 1 && (
        <p className="insp-pages">
          Cited on pages{" "}
          {pages.map((pageNumber) => (
            <button
              key={pageNumber}
              type="button"
              aria-pressed={pageNumber === page}
              onClick={() => onJump(pageNumber)}
            >
              {pageNumber}
            </button>
          ))}
        </p>
      )}
      {[...fallbacks.entries()].map(([quality, names]) => (
        <p key={quality} className="insp-notice">
          <b>{names.join(", ")}.</b> {QUALITY_NOTE[quality]}
        </p>
      ))}
      {blockIds.map((blockId) => {
        const found = blocks.get(blockId);
        if (found === undefined) {
          return null;
        }
        const mine = targets.filter((target) => target.blockId === blockId);
        return (
          <section key={blockId} className="insp-cited-block">
            <h3 className="insp-h3">
              {nameOf(found.block)}
              <span className="insp-muted"> on page {found.pageNumber}</span>
            </h3>
            {isTextBlock(found.block) ? (
              <CitedText
                text={found.block.content.text}
                targets={mine}
                readings={fields.filter(
                  (field) =>
                    field.reading &&
                    mine.some((target) => target.field === field.key && target.passage),
                )}
                expanded={expanded.has(blockId)}
                onToggle={() => toggle(blockId)}
                active={active}
                onActive={onActive}
              />
            ) : isTableBlock(found.block) ? (
              <CitedTable
                block={found.block}
                targets={mine}
                expanded={expanded.has(blockId)}
                onToggle={() => toggle(blockId)}
                active={active}
                onActive={onActive}
              />
            ) : null}
          </section>
        );
      })}
    </div>
  );
}
