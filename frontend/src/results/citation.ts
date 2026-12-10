import type { Observation, TextRange } from "../api/client";
import type { components } from "../api/schema";

type Citation = components["schemas"]["Citation"];
type Interpretation = components["schemas"]["Interpretation"];
type Correction = components["schemas"]["Correction"];

type Mark = {
  evidence: TextRange[];
  text: string;
  passage: boolean;
};

export type Cited = {
  marks: Mark[];
  reading?: string;
  corrected: boolean;
};

function isCitation(value: { kind: string }): value is Citation {
  return value.kind === "citation";
}

function isInterpretation(value: { kind: string }): value is Interpretation {
  return value.kind === "interpretation";
}

function isCorrection(value: { kind: string }): value is Correction {
  return value.kind === "correction";
}

export function citedBy(value: unknown): Cited | null {
  if (typeof value !== "object" || value === null || !("kind" in value)) {
    return null;
  }
  const item = value as { kind: string };
  if (isCitation(item) && item.evidence.length > 0) {
    return {
      marks: [{ evidence: item.evidence, text: item.text, passage: false }],
      corrected: false,
    };
  }
  if (isCorrection(item)) {
    return {
      marks: [
        { evidence: item.citation.evidence, text: item.citation.text, passage: false },
        {
          evidence: item.interpretation.passage.evidence,
          text: item.interpretation.passage.text,
          passage: true,
        },
      ],
      reading: item.interpretation.value,
      corrected: true,
    };
  }
  if (isInterpretation(item)) {
    return {
      marks: [{ evidence: item.passage.evidence, text: item.passage.text, passage: true }],
      reading: item.value,
      corrected: false,
    };
  }
  return null;
}

export function observationHasCitation(observation: Observation, key: keyof Observation): boolean {
  return citedBy(observation[key]) !== null;
}
