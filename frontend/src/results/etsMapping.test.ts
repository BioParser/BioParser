import { describe, expect, it } from "vitest";
import { ETS_COLUMNS } from "./etsColumns";
import {
  OBSERVATION_KEY_TO_ETS_COLUMN,
  OBSERVATION_KEYS_FOR_COLUMN,
  targetFieldsForColumn,
} from "./etsMapping";

describe("etsMapping", () => {
  it("lists every data column except warnings", () => {
    const dataColumns = ETS_COLUMNS.filter((column) => column !== "warnings");
    expect(Object.keys(OBSERVATION_KEYS_FOR_COLUMN).sort()).toEqual([...dataColumns].sort());
  });

  it("maps every primary observation key to its ETS column", () => {
    const dataColumns = ETS_COLUMNS.filter((column) => column !== "warnings");
    for (const column of dataColumns) {
      const primary = OBSERVATION_KEYS_FOR_COLUMN[column][0];
      if (primary === undefined) {
        continue;
      }
      expect(
        OBSERVATION_KEY_TO_ETS_COLUMN[primary as keyof typeof OBSERVATION_KEY_TO_ETS_COLUMN],
      ).toBe(column);
    }
    expect(Object.keys(OBSERVATION_KEY_TO_ETS_COLUMN).length).toBe(
      dataColumns.filter((column) => OBSERVATION_KEYS_FOR_COLUMN[column].length > 0).length,
    );
  });

  it("renames observation JSON keys to ETS column ids", () => {
    expect(OBSERVATION_KEY_TO_ETS_COLUMN.traitCode).toBe("traitName");
    expect(OBSERVATION_KEY_TO_ETS_COLUMN.taxonClass).toBe("class");
    expect(OBSERVATION_KEY_TO_ETS_COLUMN.measurementValueMin).toBe("measurementValue_min");
  });

  it("derives locate fields from observation keys", () => {
    expect(targetFieldsForColumn("scientificName")).toEqual([
      "scientificName",
      "verbatimScientificName",
    ]);
    expect(targetFieldsForColumn("traitName")).toEqual(["traitName"]);
    expect(targetFieldsForColumn("class")).toEqual(["class"]);
    expect(targetFieldsForColumn("measurementValue_min")).toEqual(["measurementValue_min"]);
  });
});
