import type { EtsRow } from "../api/client";
import type { EtsColumn } from "./fieldLabels";

// Controlled values the API accepts on PATCH. Display uses rowCellText (e.g. Yes/No for booleans).
// Keep lists in sync with src/bioparser/ets/vocab.py via tests/fixtures/ets_edit_vocab.json.
export const EDIT_VOCAB: Partial<Record<EtsColumn, readonly string[]>> = {
  sex: ["male", "female", "subadult", "unknown", "hermaphrodite", "mixed"],
  basisOfRecord: [
    "LivingSpecimen",
    "PreservedSpecimen",
    "FossilSpecimen",
    "literatureData",
    "traitDatabase",
    "expertKnowledge",
  ],
  aggregateMeasure: ["TRUE", "FALSE"],
};

export function isVocabColumn(column: EtsColumn): boolean {
  return Object.hasOwn(EDIT_VOCAB, column);
}

export function vocabOptions(column: EtsColumn): readonly string[] {
  return EDIT_VOCAB[column] ?? [];
}

/** Cell text from an EtsRow for edit drafts and PATCH, not display labels. */
export function etsCellText(row: EtsRow, column: EtsColumn): string {
  const value = row[column];
  if (column === "aggregateMeasure") {
    if (typeof value === "boolean") {
      return value ? "TRUE" : "FALSE";
    }
    if (value === "TRUE" || value === "FALSE") {
      return value;
    }
    return "";
  }
  if (value == null) {
    return "";
  }
  if (typeof value === "boolean") {
    return value ? "TRUE" : "FALSE";
  }
  const text = String(value).trim();
  return text === "" ? "" : text;
}

export function vocabOptionLabel(column: EtsColumn, optionValue: string): string {
  if (column === "aggregateMeasure") {
    if (optionValue === "TRUE") {
      return "Yes";
    }
    if (optionValue === "FALSE") {
      return "No";
    }
  }
  return optionValue;
}

/** True when a PATCH ``set`` value matches the extractor row, including vocab case folding. */
export function etsSetMatchesExtraction(
  column: EtsColumn,
  raw: string,
  extracted: string,
): boolean {
  if (raw === extracted) {
    return true;
  }
  try {
    const parsed = parseEtsCellValue(column, raw);
    if (parsed === null) {
      return extracted === "";
    }
    if (column === "aggregateMeasure") {
      return extracted === parsed;
    }
    return String(parsed) === extracted;
  } catch {
    return false;
  }
}

/** Parse a PATCH cell value into the shape stored on an EtsRow. */
export function parseEtsCellValue(column: EtsColumn, raw: string): string | null {
  if (raw === "") {
    return null;
  }
  if (column === "aggregateMeasure") {
    const folded = raw.trim().toUpperCase();
    if (folded === "TRUE" || folded === "FALSE") {
      return folded;
    }
    throw new Error("aggregateMeasure must be TRUE or FALSE");
  }
  const options = EDIT_VOCAB[column];
  if (options !== undefined) {
    const match = options.find((option) => option.toLowerCase() === raw.trim().toLowerCase());
    if (match === undefined) {
      throw new Error(`${column} is not a recognized value`);
    }
    return match;
  }
  return raw;
}
