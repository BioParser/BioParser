import { describe, expect, it } from "vitest";
import type { components } from "../api/schema";
import {
  applyEtsEditPatch,
  mergeEtsResponse,
  MockEtsEditError,
  resetEtsEdits,
} from "../../mock/etsEdits";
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
          { observation_index: 0, column: "individualCount", action: "clear" },
          { observation_index: 0, column: "eventDate", action: "clear" },
        ],
      },
      rows,
    );
    const merged = mergeEtsResponse(jobId, {
      bibliographicCitation: "",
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

  it("coerces aggregateMeasure to a boolean on merge", () => {
    resetEtsEdits();
    const jobId = "job-agg";
    const rows = [sampleRow({ aggregateMeasure: false })];
    applyEtsEditPatch(
      jobId,
      {
        edits: [{ observation_index: 0, column: "aggregateMeasure", action: "set", value: "TRUE" }],
      },
      rows,
    );
    const merged = mergeEtsResponse(jobId, {
      bibliographicCitation: "",
      author: "",
      rows,
    });
    expect(merged.rows[0]?.aggregateMeasure).toBe(true);
  });

  it("rejects invalid sex wire values", () => {
    resetEtsEdits();
    const rows = [sampleRow({ sex: null })];
    expect(() =>
      applyEtsEditPatch(
        "job-bad-sex",
        {
          edits: [{ observation_index: 0, column: "sex", action: "set", value: "M" }],
        },
        rows,
      ),
    ).toThrow(MockEtsEditError);
  });

  it("normalizes vocab set to revert when matching extraction", () => {
    resetEtsEdits();
    const jobId = "job-norm";
    const rows = [sampleRow({ sex: "female" })];
    applyEtsEditPatch(
      jobId,
      {
        edits: [{ observation_index: 0, column: "sex", action: "set", value: "Female" }],
      },
      rows,
    );
    const merged = mergeEtsResponse(jobId, {
      bibliographicCitation: "",
      author: "",
      rows,
    });
    expect(merged.rows[0]?.sex).toBe("female");
    expect(parseWarnings(merged.rows[0]?.warnings ?? "")).not.toContain("hand_edited:sex");
  });

  it("normalizes clear to revert when extraction is already empty", () => {
    resetEtsEdits();
    const jobId = "job-clear";
    const rows = [sampleRow({ eventDate: null })];
    applyEtsEditPatch(
      jobId,
      {
        edits: [{ observation_index: 0, column: "eventDate", action: "clear" }],
      },
      rows,
    );
    const merged = mergeEtsResponse(jobId, {
      bibliographicCitation: "",
      author: "",
      rows,
    });
    expect(parseWarnings(merged.rows[0]?.warnings ?? "")).not.toContain("hand_edited:eventDate");
  });

  it("normalizes basisOfRecord set to revert when matching extraction", () => {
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
            action: "set",
            value: "LITERATUREDATA",
          },
        ],
      },
      rows,
    );
    const merged = mergeEtsResponse(jobId, {
      bibliographicCitation: "",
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
        edits: [
          { observation_index: 0, column: "taxonClass", action: "set", value: "Aves" },
        ],
      },
      rows,
    );
    const merged = mergeEtsResponse(jobId, {
      bibliographicCitation: "",
      author: "",
      rows,
    });
    expect(merged.rows[0]?.class).toBe("Aves");
  });

  it("rejects invalid aggregateMeasure wire values", () => {
    resetEtsEdits();
    const rows = [sampleRow({ aggregateMeasure: false })];
    expect(() =>
      applyEtsEditPatch(
        "job-bad",
        {
          edits: [
            { observation_index: 0, column: "aggregateMeasure", action: "set", value: "Yes" },
          ],
        },
        rows,
      ),
    ).toThrow(MockEtsEditError);
  });
});