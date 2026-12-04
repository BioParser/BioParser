import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { buildResults } from "./results/observations.ts";

// The fixture paper and the MinerU parse of it. Extraction rows are built from that parse
// when the server starts. Replacing the JSON is a maintainer step.

const PDF = new URL("../../tests/parser/fixtures/plos-biology-1002000.pdf", import.meta.url);
const PARSER = new URL("./fixtures/plos-biology-1002000.mineru.json", import.meta.url);

export const pdfBytes = readFileSync(PDF);
export const parserJson = readFileSync(PARSER);
export const checksum = createHash("sha256").update(pdfBytes).digest("hex");

const built = buildResults(JSON.parse(parserJson.toString()) as unknown, checksum);
export const extraction = built.extraction;
export const ets = built.ets;

export const emptyExtraction = {
  schema_version: "2",
  extractor: "default",
  extractor_version: "2",
  observations: [],
};
export const emptyEts = { bibliographicCitation: checksum, author: "BioParser", rows: [] };
