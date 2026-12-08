import { describe, expect, it } from "vitest";
import fixture from "../../../tests/fixtures/ets_edit_vocab.json";
import {
  EDIT_VOCAB,
  parseWireCellValue,
  wireSetMatchesExtraction,
} from "./editVocab";

describe("editVocab fixture parity", () => {
  it("matches tests/fixtures/ets_edit_vocab.json", () => {
    expect([...(EDIT_VOCAB.sex ?? [])]).toEqual(fixture.sex);
    expect([...(EDIT_VOCAB.basisOfRecord ?? [])]).toEqual(fixture.basisOfRecord);
    expect([...(EDIT_VOCAB.aggregateMeasure ?? [])]).toEqual(fixture.aggregateMeasureWire);
  });
});

describe("parseWireCellValue", () => {
  it("folds sex and basisOfRecord case", () => {
    expect(parseWireCellValue("sex", "Female")).toBe("female");
    expect(parseWireCellValue("basisOfRecord", "literaturedata")).toBe("literatureData");
  });

  it("accepts aggregate wire case", () => {
    expect(parseWireCellValue("aggregateMeasure", "true")).toBe(true);
    expect(parseWireCellValue("aggregateMeasure", "FALSE")).toBe(false);
  });
});

describe("wireSetMatchesExtraction", () => {
  it("treats vocab case differences as matching extraction", () => {
    expect(wireSetMatchesExtraction("sex", "Female", "female")).toBe(true);
    expect(wireSetMatchesExtraction("aggregateMeasure", "true", "TRUE")).toBe(true);
  });
});