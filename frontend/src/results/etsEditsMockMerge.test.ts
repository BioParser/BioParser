import { describe, expect, it } from "vitest";
import {
  applyEtsEditPatch,
  MockEtsEditError,
  mergeEtsResponse,
  resetEtsEdits,
} from "../../mock/etsEdits";
import type { components } from "../api/schema";
import { parseWarnings } from "./warnings";

type EtsRow = components["schemas"]["EtsRow"];

function sampleRow(overrides: Partial<EtsRow> = {}): EtsRow {
  return {
    measurementID: "m1",
    verbatimTraitName: "body mass",
    warnings: "not_numeric:individualCount | not_a_date:eventDate",
    individualCount: "many",
    eventDate: "spring 2011",
    ...overrides,
  } as EtsRow;
}

describe("mock mergeEtsResponse", () => {
  it("clears values and drops warnings that named the column", () => {
    resetEtsEdits();
    const jobId = "job-1";
    const rows = [sampleRow()];
    applyEtsEditPatch(
      jobId,
      {
        edits: [
          { observation_index: 0, column: "individualCount", value: "" },
          { observation_index: 0, column: "eventDate", value: "" },
        ],
      },
      rows,
    );
    const merged = mergeEtsResponse(jobId, {
      bibliographicCitation: null,
      author: "",
      rows,
    });
    expect(merged.rows[0]?.individualCount).toBeNull();
    expect(merged.rows[0]?.eventDate).toBeNull();
    expect(parseWarnings(merged.rows[0]?.warnings ?? "").sort()).toEqual([
      "hand_edited:eventDate",
      "hand_edited:individualCount",
    ]);
  });

  it("normalizes aggregateMeasure on merge", () => {
    resetEtsEdits();
    const jobId = "job-agg";
    const rows = [sampleRow({ aggregateMeasure: "FALSE" })];
    applyEtsEditPatch(
      jobId,
      {
        edits: [{ observation_index: 0, column: "aggregateMeasure", value: "TRUE" }],
      },
      rows,
    );
    const merged = mergeEtsResponse(jobId, {
      bibliographicCitation: null,
      author: "",
      rows,
    });
    expect(merged.rows[0]?.aggregateMeasure).toBe("TRUE");
  });

  it("rejects invalid sex values", () => {
    resetEtsEdits();
    const rows = [sampleRow({ sex: null })];
    expect(() =>
      applyEtsEditPatch(
        "job-bad-sex",
        {
          edits: [{ observation_index: 0, column: "sex", value: "M" }],
        },
        rows,
      ),
    ).toThrow(MockEtsEditError);
  });

  it("normalizes vocab set to null when matching extraction", () => {
    resetEtsEdits();
    const jobId = "job-norm";
    const rows = [sampleRow({ sex: "female" })];
    applyEtsEditPatch(
      jobId,
      {
        edits: [{ observation_index: 0, column: "sex", value: "Female" }],
      },
      rows,
    );
    const merged = mergeEtsResponse(jobId, {
      bibliographicCitation: null,
      author: "",
      rows,
    });
    expect(merged.rows[0]?.sex).toBe("female");
    expect(parseWarnings(merged.rows[0]?.warnings ?? "")).not.toContain("hand_edited:sex");
  });

  it("normalizes empty clear to null when extraction is already empty", () => {
    resetEtsEdits();
    const jobId = "job-clear";
    const rows = [sampleRow({ eventDate: null })];
    applyEtsEditPatch(
      jobId,
      {
        edits: [{ observation_index: 0, column: "eventDate", value: "" }],
      },
      rows,
    );
    const merged = mergeEtsResponse(jobId, {
      bibliographicCitation: null,
      author: "",
      rows,
    });
    expect(parseWarnings(merged.rows[0]?.warnings ?? "")).not.toContain("hand_edited:eventDate");
  });

  it("normalizes basisOfRecord to null when matching extraction", () => {
    resetEtsEdits();
    const jobId = "job-basis";
    const rows = [sampleRow({ basisOfRecord: "literatureData" })];
    applyEtsEditPatch(
      jobId,
      {
        edits: [
          {
            observation_index: 0,
            column: "basisOfRecord",
            value: "LITERATUREDATA",
          },
        ],
      },
      rows,
    );
    const merged = mergeEtsResponse(jobId, {
      bibliographicCitation: null,
      author: "",
      rows,
    });
    expect(merged.rows[0]?.basisOfRecord).toBe("literatureData");
    expect(parseWarnings(merged.rows[0]?.warnings ?? "")).not.toContain(
      "hand_edited:basisOfRecord",
    );
  });

  it("accepts taxonClass as an API column alias", () => {
    resetEtsEdits();
    const jobId = "job-class";
    const rows = [sampleRow({ class: "Mammalia" })];
    applyEtsEditPatch(
      jobId,
      {
        edits: [{ observation_index: 0, column: "taxonClass", value: "Aves" }],
      },
      rows,
    );
    const merged = mergeEtsResponse(jobId, {
      bibliographicCitation: null,
      author: "",
      rows,
    });
    expect(merged.rows[0]?.class).toBe("Aves");
  });

  it("rejects invalid aggregateMeasure values", () => {
    resetEtsEdits();
    const rows = [sampleRow({ aggregateMeasure: "FALSE" })];
    expect(() =>
      applyEtsEditPatch(
        "job-bad",
        {
          edits: [{ observation_index: 0, column: "aggregateMeasure", value: "Yes" }],
        },
        rows,
      ),
    ).toThrow(MockEtsEditError);
  });
});
