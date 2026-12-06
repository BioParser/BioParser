import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import {
  buildEts,
  buildExtraction,
  showcase,
  tableObservations,
  textObservations,
} from "./results/observations.ts";

// The fixture paper and the MinerU parse of it. Extraction rows are built from that parse
// when the server starts. Replacing the JSON is a maintainer step.

const PDF = new URL("../../tests/parser/fixtures/plos-biology-1002000.pdf", import.meta.url);
const PARSER = new URL("./fixtures/plos-biology-1002000.mineru.json", import.meta.url);

export const pdfBytes = readFileSync(PDF);
export const parserJson = readFileSync(PARSER);
export const checksum = createHash("sha256").update(pdfBytes).digest("hex");

const parser = JSON.parse(parserJson.toString()) as unknown;

function pack(observations: Record<string, unknown>[]) {
  return {
    extraction: buildExtraction(observations),
    ets: buildEts(observations, checksum),
  };
}

// Three done jobs, three bodies. The showcase is the table-cell walk. The others are not copies of it.
export const textResults = pack(textObservations(parser, 3));
export const tableResults = pack(tableObservations(parser, 6));
export const showcaseResults = pack(showcase(parser));

export const emptyExtraction = {
  schema_version: "2",
  extractor: "default",
  extractor_version: "2",
  observations: [],
};
export const emptyEts = { bibliographicCitation: checksum, author: "BioParser", rows: [] };
