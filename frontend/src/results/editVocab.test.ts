import { describe, expect, it } from "vitest";
import fixture from "../../../tests/fixtures/ets_edit_vocab.json";
import { EDIT_VOCAB, etsSetMatchesExtraction, parseEtsCellValue } from "./editVocab";

describe("editVocab fixture parity", () => {
  it("matches tests/fixtures/ets_edit_vocab.json", () => {
    expect([...(EDIT_VOCAB.sex ?? [])]).toEqual(fixture.sex);
    expect([...(EDIT_VOCAB.basisOfRecord ?? [])]).toEqual(fixture.basisOfRecord);
    expect([...(EDIT_VOCAB.aggregateMeasure ?? [])]).toEqual(fixture.aggregateMeasure);
  });
});

describe("parseEtsCellValue", () => {
  it("folds sex and basisOfRecord case", () => {
    expect(parseEtsCellValue("sex", "Female")).toBe("female");
    expect(parseEtsCellValue("basisOfRecord", "literaturedata")).toBe("literatureData");
  });

  it("accepts aggregateMeasure case folding", () => {
    expect(parseEtsCellValue("aggregateMeasure", "true")).toBe("TRUE");
    expect(parseEtsCellValue("aggregateMeasure", "FALSE")).toBe("FALSE");
  });
});

describe("etsSetMatchesExtraction", () => {
  it("treats vocab case differences as matching extraction", () => {
    expect(etsSetMatchesExtraction("sex", "Female", "female")).toBe(true);
    expect(etsSetMatchesExtraction("aggregateMeasure", "true", "TRUE")).toBe(true);
  });
});
