import { describe, expect, it } from "vitest";
import type { EtsRow, Observation } from "../api/client";
import { ETS_COLUMNS } from "./etsColumns";
import { FIELD_LABELS } from "./fieldLabels";
import { otherCodes, rowFields } from "./fields";

function row(overrides: Partial<EtsRow> = {}): EtsRow {
  return {
    verbatimTraitName: "body mass",
    verbatimScientificName: "M. musculus",
    measurementID: "1",
    warnings: "",
    references: "abc",
    ...overrides,
  };
}

describe("FIELD_LABELS", () => {
  it("has a distinct label for every ETS column", () => {
    const labels = ETS_COLUMNS.map((column) => FIELD_LABELS[column]);
    expect(labels.every((label) => label.length > 0)).toBe(true);
    expect(new Set(labels).size).toBe(ETS_COLUMNS.length);
  });

  // A curator matches the label with the CSV header, so it keeps every word of the term.
  it.each(ETS_COLUMNS)("labels %s with its own term, split into words", (column) => {
    const words = (text: string) => text.replace(/[\s_]/g, "").toLowerCase();
    expect(words(FIELD_LABELS[column])).toBe(words(column));
  });
});

describe("rowFields", () => {
  it("lists filled columns in ETS order, without warnings or empty columns", () => {
    const fields = rowFields(row({ occurrenceRemarks: "last", traitID: "first" }), []);
    const columns = fields.map((field) => field.column);
    expect(columns[0]).toBe("traitID");
    expect(columns.at(-1)).toBe("occurrenceRemarks");
    expect(columns).not.toContain("warnings");
    expect(columns).not.toContain("measurementMethod");
    expect(fields[0]).toEqual({
      column: "traitID",
      label: "Trait ID",
      value: "first",
      codes: [],
      clickable: false,
    });
  });

  it("leaves out an empty column", () => {
    const fields = rowFields(
      row({ sex: null, lifeStage: "", habitat: " \n ", references: null }),
      [],
    );
    const columns = fields.map((field) => field.column);
    expect(columns).not.toContain("sex");
    expect(columns).not.toContain("lifeStage");
    expect(columns).not.toContain("measurementMethod");
    expect(columns).not.toContain("references");
    expect(columns).not.toContain("habitat");
  });

  it("writes aggregateMeasure as Yes or No, and keeps false", () => {
    const value = (aggregateMeasure: "TRUE" | "FALSE") =>
      rowFields(row({ aggregateMeasure }), []).find((field) => field.column === "aggregateMeasure")
        ?.value;
    expect(value("TRUE")).toBe("Yes");
    expect(value("FALSE")).toBe("No");
  });

  it("lists an empty column when a warning or hand-edit code names it", () => {
    const fields = rowFields(row({ verbatimTraitName: null }), ["hand_edited:verbatimTraitName"]);
    expect(fields.find((field) => field.column === "verbatimTraitName")).toMatchObject({
      value: null,
      codes: ["hand_edited:verbatimTraitName"],
    });
  });

  it("lists a vocab column when an invalid stored edit was not applied", () => {
    const fields = rowFields(row({ sex: "female" }), ["invalid_hand_edit:sex"]);
    expect(fields.find((field) => field.column === "sex")).toMatchObject({
      value: "female",
      codes: ["invalid_hand_edit:sex"],
    });
  });

  it("gives each column the codes that name it, and keeps an empty named column", () => {
    const codes = ["not_numeric:age", "not_a_date:year,month,day", "not_numeric:age"];
    const fields = rowFields(row({ age: "about 3", year: "2001" }), codes);
    const byColumn = new Map(fields.map((field) => [field.column, field]));
    // A code repeated in the row is shown once.
    expect(byColumn.get("age")?.codes).toEqual(["not_numeric:age"]);
    expect(byColumn.get("year")).toMatchObject({ value: "2001", codes: [codes[1]] });
    expect(byColumn.get("month")).toMatchObject({ value: null, codes: [codes[1]] });
    expect(byColumn.get("day")).toMatchObject({ value: null, codes: [codes[1]] });
  });

  it("marks a field clickable when the observation cites it on the PDF", () => {
    const observation = {
      traitName: {
        kind: "interpretation",
        value: "body mass",
        passage: {
          kind: "citation",
          text: "BM = body mass",
          evidence: [{ block_id: "b1", start: 0, end: 14 }],
        },
      },
      verbatimTraitName: {
        kind: "citation",
        text: "BM",
        evidence: [{ block_id: "b1", start: 0, end: 2 }],
      },
      verbatimTraitValue: {
        kind: "citation",
        text: "10",
        evidence: [{ block_id: "b1", start: 5, end: 7 }],
      },
    } satisfies Observation;
    const fields = rowFields(
      row({ traitName: "body mass", verbatimTraitName: "BM", taxonRank: "species" }),
      [],
      observation,
    );
    const rank = fields.find((field) => field.column === "taxonRank");
    const derivedTrait = fields.find((field) => field.column === "traitName");
    const trait = fields.find((field) => field.column === "verbatimTraitName");
    expect(rank).toMatchObject({ clickable: false });
    expect(derivedTrait).toMatchObject({ clickable: true });
    expect(trait).toMatchObject({ clickable: true });
  });

  it("ignores a code that names no ETS column", () => {
    const fields = rowFields(row(), ["new_kind:notAColumn", "no_colon"]);
    expect(fields.every((field) => field.codes.length === 0)).toBe(true);
    expect(fields.map((field) => field.column)).toEqual([
      "verbatimTraitName",
      "verbatimScientificName",
      "measurementID",
      "references",
    ]);
  });
});

describe("otherCodes", () => {
  it("keeps the codes that name none of the listed fields, each once", () => {
    const codes = [
      "not_numeric:age",
      "no_colon",
      "new_kind:notAColumn",
      "no_colon",
      "new_kind:warnings", // the warnings column is not listed
    ];
    const fields = rowFields(row(), codes);
    expect(otherCodes(fields, codes)).toEqual([
      "no_colon",
      "new_kind:notAColumn",
      "new_kind:warnings",
    ]);
  });

  it("is empty when every code names a listed field", () => {
    const codes = ["not_numeric:age", "not_a_date:year,month,day"];
    expect(otherCodes(rowFields(row(), codes), codes)).toEqual([]);
  });
});
