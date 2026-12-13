import { type EtsColumn, FIELD_LABELS } from "./fieldLabels";

// The ETS `warnings` column is one string. format_warning in src/bioparser/ets/notices.py
// writes each code as `kind:field`, and to_ets in src/bioparser/ets/adapter.py joins them
// with " | ". A row without warnings has an empty string.

export function parseWarnings(warnings: string): string[] {
  return warnings
    .split("|")
    .map((code) => code.trim())
    .filter((code) => code !== "");
}

// A column as the subject of a warning sentence: "The verbatim trait value", using the same
// words as the column's label in the field list and the table.
function subject(column: EtsColumn): string {
  return `The ${FIELD_LABELS[column].toLowerCase()}`;
}

// Each kind with the fields it can name, as the Notice models in notices.py define them.
// A code outside this table is unknown, and the UI shows it as it is (#290 catalogues codes).
const KINDS: Record<string, { fields: readonly EtsColumn[]; text: (label: string) => string }> = {
  not_numeric: {
    fields: [
      "individualCount",
      "age",
      "measurementValue_min",
      "measurementValue_max",
      "dispersion",
      "year",
      "month",
      "day",
      "decimalLongitude",
      "decimalLatitude",
      "elevation",
    ],
    text: (label) => `${label} is not a number. The printed text is kept.`,
  },
  out_of_range: {
    fields: [
      "year",
      "month",
      "day",
      "decimalLongitude",
      "decimalLatitude",
      "individualCount",
      "dispersion",
    ],
    text: (label) => `${label} is outside the range of its column. The printed number is kept.`,
  },
  not_verified: {
    fields: ["scientificName"],
    text: (label) => `${label} is the model's reading. No taxonomy lookup has confirmed it.`,
  },
  // Extraction mapping: sex and countryCode keep printed text; basis and aggregate stay empty.
  not_in_vocabulary: {
    fields: ["sex", "basisOfRecord", "aggregateMeasure", "countryCode"],
    text: (label) => `${label} is not one of the accepted values. The printed text is kept.`,
  },
  not_a_date: {
    fields: ["measurementDeterminedDate", "eventDate"],
    text: (label) => `${label} is not a calendar day. The printed text is kept.`,
  },
  ambiguous_date: {
    fields: ["measurementDeterminedDate", "eventDate"],
    text: (label) => `${label} can be read day first or month first. The printed text is kept.`,
  },
  date_mismatch: {
    fields: ["year", "month", "day"],
    text: (label) => `${label} disagrees with the event date. The stored value is kept.`,
  },
};

// Codes that are listed under a row but do not flag it, each with the short text the Flag
// column shows when a row has no other warning. The adapter writes not_verified on every
// stored name until a taxonomy lookup exists, so as a flag it would mark almost every row.
// Every other code flags a row, including a code this table does not know yet. Severity
// levels for the whole catalogue are #290.
const INFORMATIONAL: Record<string, string> = {
  "not_verified:scientificName": "Name not verified",
  "not_verified:taxonRank": "Rank not verified",
  "not_verified:traitName": "Trait not verified",
};

export function isHandEdited(code: string): boolean {
  return code.startsWith("hand_edited:");
}

export function isInvalidHandEdit(code: string): boolean {
  return code.startsWith("invalid_hand_edit:");
}

export function invalidHandEditCode(storageColumn: string): string {
  return `invalid_hand_edit:${storageColumn}`;
}

export function invalidHandEditStorageColumn(code: string): string {
  return code.slice("invalid_hand_edit:".length);
}

/** Warnings and JSON use the same keys as ``EtsColumn`` (e.g. ``class``). */
export function warningStorageKey(column: EtsColumn): string {
  return column;
}

export function etsColumnFromWarningStorage(storage: string): EtsColumn {
  return storage as EtsColumn;
}

/** Storage column named by a persisted-edit warning, or null. */
export function handEditStorageColumn(code: string): string | null {
  if (isInvalidHandEdit(code)) {
    return invalidHandEditStorageColumn(code);
  }
  if (isHandEdited(code)) {
    return code.slice("hand_edited:".length);
  }
  return null;
}

export function handEditedCode(column: string): string {
  return `hand_edited:${column}`;
}

export function invalidHandEditNamesColumn(code: string, column: EtsColumn): boolean {
  return (
    isInvalidHandEdit(code) && invalidHandEditStorageColumn(code) === warningStorageKey(column)
  );
}

// Whether this code makes its row flagged.
export function flagsRow(code: string): boolean {
  if (isHandEdited(code)) {
    return false;
  }
  return !Object.hasOwn(INFORMATIONAL, code);
}

// The short text for an informational code, or null for a code that flags its row.
export function informationalLabel(code: string): string | null {
  return Object.hasOwn(INFORMATIONAL, code) ? INFORMATIONAL[code] : null;
}

// Codes with a line of their own: a code that names several columns, or a field the adapter
// treats differently from the other fields of its kind.
const COMBINED: Record<string, string> = {
  "not_verified:taxonRank":
    "The taxon rank is inferred from the printed scientific name. No taxonomy lookup has confirmed it.",
  "not_verified:traitName":
    "The trait name is derived from the article text. No trait list lookup has confirmed it.",
  "not_in_vocabulary:basisOfRecord":
    "The basis of record is not one of the accepted values. The column is left empty.",
  "not_in_vocabulary:aggregateMeasure":
    "The aggregate measure is not one of the accepted values. The column is left empty.",
  "not_a_date:year,month,day": "The year, month, and day together are not a calendar day.",
  "bounds_reversed:measurementValue_min,measurementValue_max":
    "The measurement value min is greater than the measurement value max. Both are kept as printed.",
};

// The columns a code names: the comma-separated list after its colon, as format_warning
// writes it. An unknown kind still names its columns. A code without a colon names none.
export function namedFields(code: string): string[] {
  const separator = code.indexOf(":");
  if (separator < 0) {
    return [];
  }
  return code
    .slice(separator + 1)
    .split(",")
    .map((field) => field.trim())
    .filter((field) => field !== "");
}

// The plain-language line for a known code, or null for an unknown one.
export function warningText(code: string): string | null {
  if (isInvalidHandEdit(code)) {
    const storage = invalidHandEditStorageColumn(code);
    const etsColumn = etsColumnFromWarningStorage(storage);
    const label =
      etsColumn in FIELD_LABELS ? FIELD_LABELS[etsColumn] : storage.replaceAll(/([A-Z])/g, " $1");
    return (
      `The ${label.toLowerCase()} is not one of the accepted values. ` +
      "The edited value was not applied. Revert the field to clear this warning."
    );
  }
  if (isHandEdited(code)) {
    const storage = code.slice("hand_edited:".length);
    const etsColumn = etsColumnFromWarningStorage(storage);
    const label =
      etsColumn in FIELD_LABELS ? FIELD_LABELS[etsColumn] : storage.replaceAll(/([A-Z])/g, " $1");
    return `The ${label.toLowerCase()} was edited by hand.`;
  }
  if (Object.hasOwn(COMBINED, code)) {
    return COMBINED[code];
  }
  const separator = code.indexOf(":");
  if (separator < 0) {
    return null;
  }
  const kind = code.slice(0, separator);
  const field = code.slice(separator + 1);
  const known = Object.hasOwn(KINDS, kind) ? KINDS[kind] : undefined;
  const column = known?.fields.find((name) => name === field);
  if (known === undefined || column === undefined) {
    return null;
  }
  return known.text(subject(column));
}
