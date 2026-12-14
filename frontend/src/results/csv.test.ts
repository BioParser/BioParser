import { describe, expect, it } from "vitest";
import type { EtsRow } from "../api/client";
import { CSV_COLUMNS, csvField, toCsv } from "./csv";
import { ETS_COLUMNS } from "./etsColumns";

const DATASET = {
  bibliographicCitation: "a".repeat(64),
  author: "BioParser",
};

function row(overrides: Partial<EtsRow> = {}): EtsRow {
  return {
    verbatimTraitName: "body mass",
    verbatimScientificName: "M. musculus",
    measurementID: "1",
    warnings: "",
    references: "a".repeat(64),
    ...overrides,
  };
}

describe("csvField", () => {
  it.each([
    ["plain", "plain"],
    ["a,b", '"a,b"'],
    ['said "big"', '"said ""big"""'],
    ["line 1\nline 2", '"line 1\nline 2"'],
    ["cr\rlf", '"cr\rlf"'],
    ["Ålandsö µm", "Ålandsö µm"],
    ["", ""],
  ])("writes %j as %j", (value, expected) => {
    expect(csvField(value)).toBe(expected);
  });

  it("writes null and a missing value as an empty field, and booleans as words", () => {
    expect(csvField(null)).toBe("");
    expect(csvField(undefined)).toBe("");
    expect(csvField(true)).toBe("true");
    expect(csvField(false)).toBe("false");
  });

  it.each([
    ['=HYPERLINK("http://evil.test","click")', `"'=HYPERLINK(""http://evil.test"",""click"")"`],
    ["=1+1", "'=1+1"],
    ["+cmd|' /C calc'!A0", "'+cmd|' /C calc'!A0"],
    ["@SUM(1+1)", "'@SUM(1+1)"],
    ["\t=1+1", "'\t=1+1"],
    ["\r=1+1", `"'` + "\r=1+1" + `"`],
    ["\n=1+1", `"'` + "\n=1+1" + `"`],
    [" =1+1", "' =1+1"],
    ["  +cmd|calc", "'  +cmd|calc"],
    [" -2+3", "' -2+3"],
    ["-2+3", "'-2+3"],
    ["-cmd|calc", "'-cmd|calc"],
  ])("neutralizes spreadsheet formula injection in %j", (value, expected) => {
    expect(csvField(value)).toBe(expected);
  });

  it.each(["-12.5", "-0", "-100", "-1.2e-3"])(
    "preserves plain negative numeric measurement %j without quoting a formula prefix",
    (value) => {
      expect(csvField(value)).toBe(value);
    },
  );
});

describe("toCsv", () => {
  it("writes the header in API order with dataset columns and one CRLF line per row", () => {
    const csv = toCsv([row(), row({ measurementID: "2" })], DATASET);
    const lines = csv.split("\r\n");
    expect(lines[0]).toBe(CSV_COLUMNS.join(","));
    expect(lines).toHaveLength(4); // header, two rows, and the empty string after the last CRLF
    expect(lines[3]).toBe("");
    for (const line of [lines[1], lines[2]]) {
      const fields = parseRecord(line);
      expect(fields[CSV_COLUMNS.indexOf("bibliographicCitation")]).toBe(
        DATASET.bibliographicCitation,
      );
      expect(fields[CSV_COLUMNS.indexOf("author")]).toBe(DATASET.author);
    }
  });

  it("writes only the header for an empty result", () => {
    expect(toCsv([], DATASET)).toBe(`${CSV_COLUMNS.join(",")}\r\n`);
  });

  it("writes a null bibliographic citation as an empty field", () => {
    const [, line] = toCsv([row()], {
      bibliographicCitation: null,
      author: "BioParser",
    }).split("\r\n");
    const fields = parseRecord(line);
    expect(fields[CSV_COLUMNS.indexOf("bibliographicCitation")]).toBe("");
    expect(fields[CSV_COLUMNS.indexOf("author")]).toBe("BioParser");
  });

  it("writes null and a missing references value as an empty field", () => {
    const [, line] = toCsv([row({ references: null })], DATASET).split("\r\n");
    const fields = parseRecord(line);
    expect(fields[ETS_COLUMNS.indexOf("references")]).toBe("");
    expect(fields[CSV_COLUMNS.indexOf("bibliographicCitation")]).toBe(
      DATASET.bibliographicCitation,
    );
    expect(fields[CSV_COLUMNS.indexOf("author")]).toBe(DATASET.author);
  });

  it("keeps the warnings string as the API returned it", () => {
    const warnings = "not_verified:scientificName | not_a_date:year,month,day";
    const [, line] = toCsv([row({ warnings })], DATASET).split("\r\n");
    // The code holds commas, so the field is quoted.
    expect(line).toContain(`"${warnings}"`);
  });

  it("quotes commas, quotes, and newlines so each row parses back to its fields", () => {
    const tricky = row({
      verbatimScientificName: 'Sorex "araneus", juv.',
      measurementRemarks: "first line\r\nsecond line",
      verbatimLocality: "Åland, Suomi",
    });
    const dataset = {
      bibliographicCitation: 'Doe, J. (2024) "Boreal mammals", J. Zool., 12(3), pp. 10-20.',
      author: 'BioParser, "v1"',
    };
    // Skip the header line and drop the final CRLF; the CRLF inside the remarks is quoted.
    const record = toCsv([tricky], dataset).slice(CSV_COLUMNS.join(",").length + 2, -2);
    expect(parseRecord(record)).toEqual([
      ...ETS_COLUMNS.map((column) => String(tricky[column] ?? "")),
      dataset.bibliographicCitation,
      dataset.author,
    ]);
  });
});

// A minimal RFC 4180 reader for one record, so the test checks the round trip.
function parseRecord(record: string): string[] {
  const fields: string[] = [];
  let field = "";
  let quoted = false;
  for (let i = 0; i < record.length; i++) {
    const char = record[i];
    if (quoted) {
      if (char === '"' && record[i + 1] === '"') {
        field += '"';
        i++;
      } else if (char === '"') {
        quoted = false;
      } else {
        field += char;
      }
    } else if (char === '"') {
      quoted = true;
    } else if (char === ",") {
      fields.push(field);
      field = "";
    } else {
      field += char;
    }
  }
  fields.push(field);
  return fields;
}
