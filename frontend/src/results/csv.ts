import type { EtsRow } from "../api/client";
import { ETS_COLUMNS } from "./etsColumns";

// RFC 4180: records end with CRLF, and a field that holds a comma, a double quote, CR or LF
// is wrapped in double quotes, with each double quote inside it doubled.
const CRLF = "\r\n";
const NEEDS_QUOTES = /[",\r\n]/;
// Spreadsheet formula injection guard: cells beginning with TAB, CR, LF, or (after
// optional leading whitespace) =, +, @, or a non-numeric '-' (preserving plain negative
// numbers such as coordinates like -12.5) are prefixed with a single quote so Excel,
// LibreOffice Calc, and Google Sheets do not evaluate them as formulas.
const LEADING_CONTROL = /^[\t\r\n]/;
const FORMULA_PREFIX = /^[=+@]/;
const PLAIN_NEGATIVE_NUMBER = /^-\d+(?:\.\d+)?(?:[eE][+-]?\d+)?$/;

function neutralizeFormula(text: string): string {
  if (LEADING_CONTROL.test(text)) {
    return `'${text}`;
  }
  const trimmedStart = text.trimStart();
  if (FORMULA_PREFIX.test(trimmedStart)) {
    return `'${text}`;
  }
  if (trimmedStart.startsWith("-") && !PLAIN_NEGATIVE_NUMBER.test(text.trim())) {
    return `'${text}`;
  }
  return text;
}

export function csvField(value: string | boolean | null | undefined): string {
  if (value === null || value === undefined) {
    return "";
  }
  const raw = String(value);
  const text = typeof value === "string" ? neutralizeFormula(raw) : raw;
  return NEEDS_QUOTES.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
}

export type CsvDatasetMetadata = {
  bibliographicCitation: string | null;
  author: string;
};

export const CSV_DATASET_COLUMNS = ["bibliographicCitation", "author"] as const;
export const CSV_COLUMNS = [...ETS_COLUMNS, ...CSV_DATASET_COLUMNS] as const;

// One header line with the ETS row columns followed by the dataset metadata columns, then
// one line per row in the order given. Dataset bibliographicCitation and author are written
// on every row. Values are written as the API returned them: `warnings` keeps its " | "
// separators, and aggregateMeasure is written as TRUE or FALSE.
export function toCsv(rows: readonly EtsRow[], dataset: CsvDatasetMetadata): string {
  const datasetFields = [csvField(dataset.bibliographicCitation), csvField(dataset.author)];
  const lines = [CSV_COLUMNS.join(",")];
  for (const row of rows) {
    const fields = ETS_COLUMNS.map((column) => csvField(row[column]));
    fields.push(...datasetFields);
    lines.push(fields.join(","));
  }
  return lines.join(CRLF) + CRLF;
}
