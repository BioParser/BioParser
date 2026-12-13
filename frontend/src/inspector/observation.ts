import type { Observation, TextRange } from "../api/client";
import { citedBy } from "../results/citation";
import { ETS_COLUMNS } from "../results/etsColumns";
import { etsColumnForObservationKey } from "../results/etsMapping";
import { type EtsColumn, FIELD_LABELS } from "../results/fieldLabels";
import { type Box, type IndexedBlock, placeOnPage, type Quality, sliceOf } from "./parserBlocks";

// Observation citations resolved to inspector fields and PDF targets.

export type Target = {
  field: string;
  passage: boolean;
  blockId: string;
  pageNumber: number;
  evidence: TextRange;
  text: string;
  boxes: Box[];
  quality: Quality;
};

export type Field = {
  key: string;
  label: string;
  reading?: string;
};

const LABELS: Record<string, string> = FIELD_LABELS;

export function fieldLabel(key: string): string {
  return LABELS[key as EtsColumn] ?? key;
}

// A color class per field. Fields without a color of their own share the last one.
export function fieldClass(key: string): string {
  switch (key) {
    case "verbatimTraitValue":
      return "insp-f-value";
    case "verbatimTraitUnit":
      return "insp-f-unit";
    case "traitName":
    case "verbatimTraitName":
      return "insp-f-trait";
    case "verbatimScientificName":
    case "genus":
      return "insp-f-taxon";
    default:
      return "insp-f-other";
  }
}

function columnKey(key: string): string {
  return etsColumnForObservationKey(key);
}

export function resolveObservation(
  observation: Observation,
  blocks: ReadonlyMap<string, IndexedBlock>,
): { fields: Field[]; targets: Target[] } {
  const entries = Object.entries(observation).filter(([, value]) => value != null);
  entries.sort(([a], [b]) => etsRank(a) - etsRank(b) || a.localeCompare(b));
  const fields: Field[] = [];
  const targets: Target[] = [];
  for (const [key, value] of entries) {
    const cited = citedBy(value);
    if (cited === null) {
      continue;
    }
    const column = columnKey(key);
    fields.push({
      key: column,
      label: cited.corrected ? `${fieldLabel(column)} (corrected)` : fieldLabel(column),
      reading: cited.reading,
    });
    const spans = cited.marks.flatMap((mark) =>
      mark.evidence.map((evidence) => ({ evidence, passage: mark.passage, text: mark.text })),
    );
    for (const span of spans) {
      const found = blocks.get(span.evidence.block_id);
      if (found === undefined) {
        continue;
      }
      targets.push({
        field: column,
        passage: span.passage,
        blockId: span.evidence.block_id,
        pageNumber: found.pageNumber,
        evidence: span.evidence,
        text: sliceOf(found.block, span.evidence) ?? span.text,
        ...placeOnPage(found.block, span.evidence),
      });
    }
  }
  const shown = fields.filter((field) => etsRank(field.key) < ETS_COLUMNS.length);
  shown.sort((a, b) => etsRank(a.key) - etsRank(b.key));
  const keys = new Set(shown.map((field) => field.key));
  return { fields: shown, targets: targets.filter((target) => keys.has(target.field)) };
}

function etsRank(key: string): number {
  const index = ETS_COLUMNS.indexOf(columnKey(key) as EtsColumn);
  return index === -1 ? ETS_COLUMNS.length : index;
}
