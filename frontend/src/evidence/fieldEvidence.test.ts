import { describe, expect, it } from "vitest";
import { fieldEvidence, parseEvidenceField } from "./fieldEvidence";
import type { components } from "../api/schema";

type Observation = components["schemas"]["Observation"];

const citation = {
  kind: "citation" as const,
  text: "12",
  evidence: [{ block_id: "b0", start: 0, end: 2 }],
};
const observation: Observation = {
  verbatimTraitName: citation,
  verbatimTraitValue: citation,
  taxonClass: citation,
  measurementValueMin: citation,
  measurementValueMax: citation,
};

describe("field evidence", () => {
  it("maps ETS aliases to the observation's source fields", () => {
    for (const column of ["class", "measurementValue_min", "measurementValue_max"]) {
      expect(fieldEvidence(observation, column)).toBe(citation);
    }
  });

  it("has no evidence for derived columns, absent fields, or inherited keys", () => {
    for (const column of [
      "traitID",
      "traitName",
      "taxonID",
      "taxonRank",
      "measurementID",
      "references",
      "warnings",
      "sex",
      "toString",
      "__proto__",
    ]) {
      expect(fieldEvidence(observation, column)).toBeNull();
    }
  });

  it("accepts only source field names from the URL", () => {
    expect(parseEvidenceField("sex")).toBe("sex");
    expect(parseEvidenceField("measurementValue_min")).toBe("measurementValue_min");
    for (const value of [
      null,
      "",
      "unknown",
      "measurementValueMin",
      "constructor",
      "traitID",
      "traitName",
      "taxonID",
      "taxonRank",
      "measurementID",
      "warnings",
      "references",
    ]) {
      expect(parseEvidenceField(value)).toBeNull();
    }
  });
});
