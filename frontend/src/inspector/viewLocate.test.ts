import { describe, expect, it } from "vitest";
import type { Target } from "./observation";
import { locate, locateWithSoftFallback, rangeFallbackChain } from "./viewLocate";

function target(field: string, page: number, boxes = 1): Target {
  return {
    field,
    passage: false,
    blockId: "b0",
    pageNumber: page,
    evidence: { block_id: "b0", start: 0, end: 1 },
    text: "x",
    boxes: boxes > 0 ? [{ x0: 0.1, y0: 0.2, x1: 0.3, y1: 0.4 }] : [],
    quality: boxes > 0 ? "glyph" : "block",
  };
}

const resolved = {
  targets: [target("measurementValue_min", 2), target("measurementValue_max", 3)],
};

describe("rangeFallbackChain", () => {
  it("walks mean, then min, then max for the value column", () => {
    expect(rangeFallbackChain("verbatimTraitValue")).toEqual([
      "verbatimTraitValue",
      "measurementValue_min",
      "measurementValue_max",
    ]);
  });

  it("walks min, max, then mean columns for the minimum column", () => {
    expect(rangeFallbackChain("measurementValue_min")).toEqual([
      "measurementValue_min",
      "measurementValue_max",
      "verbatimTraitValue",
      "traitValue",
    ]);
  });
});

describe("locateWithSoftFallback", () => {
  it("keeps the requested field but uses min boxes when mean is missing", () => {
    expect(locateWithSoftFallback(resolved, "verbatimTraitValue")).toEqual(
      target("measurementValue_min", 2),
    );
  });

  it("uses mean boxes when mean is placed", () => {
    const withMean = {
      targets: [target("verbatimTraitValue", 1), target("measurementValue_min", 2)],
    };
    expect(locateWithSoftFallback(withMean, "verbatimTraitValue")).toEqual(
      target("verbatimTraitValue", 1),
    );
  });

  it("falls from min to max when min has no boxes", () => {
    const onlyMax = {
      targets: [target("measurementValue_min", 2, 0), target("measurementValue_max", 3)],
    };
    expect(locateWithSoftFallback(onlyMax, "measurementValue_min")).toEqual(
      target("measurementValue_max", 3),
    );
  });

  it("falls from max to min when max has no boxes", () => {
    const onlyMin = {
      targets: [target("measurementValue_max", 3, 0), target("measurementValue_min", 2)],
    };
    expect(locateWithSoftFallback(onlyMin, "measurementValue_max")).toEqual(
      target("measurementValue_min", 2),
    );
  });

  it("falls from min to mean when max is absent", () => {
    const meanOnly = {
      targets: [target("verbatimTraitValue", 1), target("measurementValue_min", 2, 0)],
    };
    expect(locateWithSoftFallback(meanOnly, "measurementValue_min")).toEqual(
      target("verbatimTraitValue", 1),
    );
  });

  it("uses plain locate for unrelated fields", () => {
    const taxon = { targets: [target("kingdom", 4)] };
    expect(locate(taxon, "kingdom")).toEqual(target("kingdom", 4));
    expect(locateWithSoftFallback(taxon, "kingdom")).toEqual(target("kingdom", 4));
  });
});
