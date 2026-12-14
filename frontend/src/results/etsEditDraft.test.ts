import { describe, expect, it } from "vitest";
import type { EtsRow } from "../api/client";
import { etsCellText } from "./editVocab";
import {
  buildEtsEditOps,
  draftFromRow,
  type RowEditDraft,
  syncDraftAfterSave,
  visibleEditColumns,
} from "./etsEditDraft";
import type { EtsColumn } from "./fieldLabels";

function emptyDraft(): RowEditDraft {
  return {
    values: {},
    added: new Set(),
    reverted: new Set(),
    emptied: new Set(),
    baseline: {},
  };
}

describe("buildEtsEditOps", () => {
  const merged: EtsRow = {
    verbatimTraitName: "body mass",
    verbatimTraitValue: "12",
    measurementID: "1",
    warnings: "",
  };
  const extractor: EtsRow = {
    verbatimTraitName: "body mass",
    verbatimTraitValue: "12",
    measurementID: "1",
    warnings: "",
  };

  it("sends TRUE and FALSE for aggregateMeasure, not Yes and No", () => {
    const mergedAgg: EtsRow = {
      ...merged,
      aggregateMeasure: "TRUE",
    };
    const extractorAgg: EtsRow = {
      ...extractor,
      aggregateMeasure: "FALSE",
    };
    const draft = {
      ...emptyDraft(),
      values: { aggregateMeasure: "TRUE" },
      baseline: { aggregateMeasure: "FALSE" },
    };
    expect(buildEtsEditOps(0, mergedAgg, extractorAgg, draft)).toEqual([
      {
        observation_index: 0,
        column: "aggregateMeasure",
        value: "TRUE",
      },
    ]);
  });

  it("emits set when a value changes", () => {
    const draft = {
      ...emptyDraft(),
      values: { verbatimTraitValue: "9" },
      baseline: { verbatimTraitValue: "12" },
    };
    expect(buildEtsEditOps(0, merged, extractor, draft)).toEqual([
      {
        observation_index: 0,
        column: "verbatimTraitValue",
        value: "9",
      },
    ]);
  });

  it("emits null when the curator reverts a column", () => {
    const draft = {
      ...emptyDraft(),
      reverted: new Set<EtsColumn>(["verbatimTraitValue"]),
      emptied: new Set<EtsColumn>(),
      baseline: { verbatimTraitValue: "draft" },
    };
    expect(buildEtsEditOps(0, merged, extractor, draft)).toEqual([
      {
        observation_index: 0,
        column: "verbatimTraitValue",
        value: null,
      },
    ]);
  });

  it("emits null when the draft matches extraction", () => {
    const draft = {
      ...emptyDraft(),
      values: { verbatimTraitValue: "12" },
      baseline: { verbatimTraitValue: "9" },
    };
    expect(buildEtsEditOps(0, merged, extractor, draft)).toEqual([
      {
        observation_index: 0,
        column: "verbatimTraitValue",
        value: null,
      },
    ]);
  });

  it("does not persist added fields that are still empty", () => {
    const draft = {
      ...emptyDraft(),
      values: { eventDate: "" },
      added: new Set<EtsColumn>(["eventDate"]),
      baseline: {},
    };
    expect(buildEtsEditOps(0, merged, extractor, draft)).toEqual([]);
  });

  it("does not auto-revert added fields that match extraction", () => {
    const draft = {
      ...emptyDraft(),
      values: { verbatimTraitValue: "12" },
      added: new Set<EtsColumn>(["verbatimTraitValue"]),
      baseline: {},
    };
    expect(buildEtsEditOps(0, merged, extractor, draft)).toEqual([]);
  });

  it("clears a persisted added field when the curator reverts it to empty", () => {
    const mergedWithDate = { ...merged, eventDate: "2020" };
    const draft = {
      ...emptyDraft(),
      values: { eventDate: "" },
      added: new Set<EtsColumn>(["eventDate"]),
      baseline: { eventDate: "2020" },
    };
    expect(buildEtsEditOps(0, mergedWithDate, extractor, draft)).toEqual([
      {
        observation_index: 0,
        column: "eventDate",
        value: "",
      },
    ]);
  });

  it("clears existing overrides instead of reverting when emptied", () => {
    const draft = {
      ...emptyDraft(),
      values: { verbatimTraitValue: "" },
      baseline: { verbatimTraitValue: "9" },
    };
    expect(buildEtsEditOps(0, merged, extractor, draft)).toEqual([
      {
        observation_index: 0,
        column: "verbatimTraitValue",
        value: "",
      },
    ]);
  });

  it("skips columns that still match the saved baseline", () => {
    const draft = {
      ...emptyDraft(),
      values: { verbatimTraitValue: "12", verbatimTraitName: "body mass" },
      baseline: { verbatimTraitValue: "12", verbatimTraitName: "body mass" },
    };
    expect(buildEtsEditOps(0, merged, extractor, draft)).toEqual([]);
  });
});

describe("visibleEditColumns", () => {
  it("keeps reverted columns visible when they are seeded from the row", () => {
    const draft = {
      ...emptyDraft(),
      values: { verbatimTraitValue: "draft" },
      reverted: new Set<EtsColumn>(["verbatimTraitValue"]),
    };
    expect(visibleEditColumns(draft, ["verbatimTraitValue"])).toEqual(["verbatimTraitValue"]);
  });

  it("seeds emptied hand-edited columns when opening a row for edit", () => {
    const row: EtsRow = {
      verbatimTraitName: "body mass",
      eventDate: null,
      measurementID: "1",
      warnings: "hand_edited:eventDate",
    };
    const draft = draftFromRow(row, [{ column: "verbatimTraitName" }]);
    expect(draft.emptied.has("eventDate")).toBe(true);
    expect(draft.values.eventDate).toBe("");
    expect(visibleEditColumns(draft, ["verbatimTraitName"])).toContain("eventDate");
  });

  it("keeps added columns visible after they are saved", () => {
    const previous = {
      ...emptyDraft(),
      values: { eventDate: "2020" },
      added: new Set<EtsColumn>(["eventDate"]),
      baseline: { eventDate: "" },
    };
    const row: EtsRow = {
      verbatimTraitName: "body mass",
      eventDate: "2020",
      measurementID: "1",
      warnings: "",
    };
    const draft = syncDraftAfterSave(row, [{ column: "eventDate" }], previous, [
      {
        observation_index: 0,
        column: "eventDate",
        value: "2020",
      },
    ]);
    expect(draft.added.has("eventDate")).toBe(true);
    expect(draft.baseline.eventDate).toBe("2020");
    expect(visibleEditColumns(draft, [])).toContain("eventDate");
  });

  it("orders columns like ETS_COLUMNS, not alphabetically", () => {
    const draft = {
      ...emptyDraft(),
      values: {
        eventDate: "2020",
        individualCount: "2",
        verbatimTraitValue: "1",
      },
    };
    expect(visibleEditColumns(draft, [])).toEqual([
      "verbatimTraitValue",
      "individualCount",
      "eventDate",
    ]);
  });
});

describe("draftFromRow", () => {
  it("stores aggregateMeasure as TRUE/FALSE EtsRow values", () => {
    const row: EtsRow = {
      verbatimTraitName: "body mass",
      measurementID: "1",
      warnings: "",
      aggregateMeasure: "TRUE",
    };
    const draft = draftFromRow(row, [{ column: "aggregateMeasure" }]);
    expect(draft.values.aggregateMeasure).toBe("TRUE");
    expect(etsCellText(row, "aggregateMeasure")).toBe("TRUE");
  });

  it("seeds only non-empty fields", () => {
    const row: EtsRow = {
      verbatimTraitName: "trait",
      verbatimTraitValue: "1",
      measurementID: "1",
      warnings: "",
    };
    const draft = draftFromRow(row, [
      { column: "verbatimTraitName" },
      { column: "verbatimTraitValue" },
    ]);
    expect(draft.values).toEqual({
      verbatimTraitName: "trait",
      verbatimTraitValue: "1",
    });
  });
});
