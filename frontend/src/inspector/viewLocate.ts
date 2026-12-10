import { isDataColumn, targetFieldsForColumn } from "../results/etsMapping";
import type { Target } from "./observation";

// Range-only rows often cite min or max without a single printed value. These chains pick a
// page to show without changing which field the reader selected. Each step runs only when the
// prior field has no placed boxes on the PDF.

const MEAN_FIELDS = ["verbatimTraitValue", "traitValue"] as const;

const RANGE_CHAINS: Record<string, readonly string[]> = {
  verbatimTraitValue: ["verbatimTraitValue", "measurementValue_min", "measurementValue_max"],
  traitValue: ["traitValue", "verbatimTraitValue", "measurementValue_min", "measurementValue_max"],
  measurementValue_min: ["measurementValue_min", "measurementValue_max", ...MEAN_FIELDS],
  measurementValue_max: ["measurementValue_max", "measurementValue_min", ...MEAN_FIELDS],
};

export function rangeFallbackChain(field: string): readonly string[] {
  return RANGE_CHAINS[field] ?? [field];
}

function matchesFor(resolved: { targets: Target[] }, field: string): Target[] {
  const names = isDataColumn(field) ? targetFieldsForColumn(field) : [field];
  return names.flatMap((name) => resolved.targets.filter((item) => item.field === name));
}

export function locate(resolved: { targets: Target[] } | null, field: string): Target | undefined {
  if (resolved == null) {
    return undefined;
  }
  const matches = matchesFor(resolved, field);
  return matches.find((item) => item.boxes.length > 0) ?? matches[0];
}

function isPlaced(target: Target | undefined): target is Target {
  return target !== undefined && target.boxes.length > 0;
}

// The first chain member with boxes on the PDF. The selected field name stays unchanged.
export function locateWithSoftFallback(
  resolved: { targets: Target[] } | null,
  field: string,
): Target | undefined {
  if (resolved == null) {
    return undefined;
  }
  for (const candidate of rangeFallbackChain(field)) {
    const target = locate(resolved, candidate);
    if (isPlaced(target)) {
      return target;
    }
  }
  return undefined;
}
