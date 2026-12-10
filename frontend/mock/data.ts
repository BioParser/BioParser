import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import type { components } from "../src/api/schema";
import {
  buildEts,
  buildExtraction,
  buildRangeResults,
  buildResults,
  FIXTURE_BIBLIOGRAPHIC_CITATION,
  showcase,
  tableObservations,
  textObservations,
} from "./results/observations";

type Schemas = components["schemas"];

// The fixture paper and the MinerU parse of it. Extraction rows are built from that parse
// when the server starts. Replacing the JSON is a maintainer step.

const PDF = new URL("../../tests/parser/fixtures/plos-biology-1002000.pdf", import.meta.url);
const PARSER = new URL("./fixtures/plos-biology-1002000.mineru.json", import.meta.url);

export const pdfBytes = readFileSync(PDF);
export const parserJson = readFileSync(PARSER);
export const checksum = createHash("sha256").update(pdfBytes).digest("hex");

// The file is a stored MinerU artifact. The cast is the read. The rows built from it are checked.
const parser: unknown = JSON.parse(parserJson.toString());
export const parserArtifact = parser as Schemas["ParserArtifact"];

function pack(
  observations: Schemas["Observation"][],
  bibliographicCitation: string | null = FIXTURE_BIBLIOGRAPHIC_CITATION,
) {
  return {
    extraction: buildExtraction(observations, bibliographicCitation),
    ets: buildEts(observations, checksum, bibliographicCitation),
  };
}

// Done jobs use different bodies. Some include the fixture paper citation, others leave it null.
export const textResults = pack(textObservations(parser, 3), null);
export const tableResults = pack(tableObservations(parser, 6));
export const showcaseResults = pack(showcase(parser));
export const fullResults = buildResults(parser, checksum);
export const rangeResults = buildRangeResults(parser, checksum, null);

export const emptyExtraction: Schemas["ExtractionArtifact"] = {
  schema_version: "2",
  extractor: "default",
  extractor_version: "2",
  observations: [],
};
export const emptyEts: Schemas["EtsRowsResponse"] = {
  bibliographicCitation: null,
  author: "BioParser",
  rows: [],
};
