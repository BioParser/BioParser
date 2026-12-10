import type { components } from "../../src/api/schema";

type Schemas = components["schemas"];
type TextRange = Schemas["TextRange"];
type Citation = Schemas["Citation"];
type Interpretation = Schemas["Interpretation"];
type Observation = Schemas["Observation"];
type EtsRow = Schemas["EtsRow"];

/**
 * Build mock extraction and ETS rows from a parser artifact.
 * Used from mock/data.ts in Node/Vite. Not loaded in the browser.
 */

// The fixture PDF is tests/parser/fixtures/plos-biology-1002000.pdf.
export const FIXTURE_BIBLIOGRAPHIC_CITATION =
  "Lewitus, E., Kelava, I., Kalinka, A. T., Tomancak, P. and Huttner, W. B. (2014) An Adaptive Threshold in Mammalian Neocortical Evolution, PLoS Biol, 12(11), e1002000.";

function datasetMetadata(
  bibliographicCitation: string | null,
): Pick<Schemas["EtsRowsResponse"], "author" | "bibliographicCitation"> {
  return { author: "BioParser", bibliographicCitation };
}

export const EXAMPLE_WARNINGS: Record<number, [string, Partial<EtsRow>]> = {
  0: [
    "not_numeric:individualCount | not_a_date:eventDate",
    { individualCount: "several", eventDate: "spring 2011" },
  ],
  5: ["not_in_vocabulary:sex", { sex: "unknown" }],
};

const VALUE =
  /(?<![\w.])(\d+(?:\.\d+)?)\s?(g|kg|mg|mm|cm|ml|%|days|hours|species|neurons|million|billion)(?!\w)/g;
const TAXON = /Callithrix jacchus|Mus musculus|Homo sapiens|Macaca mulatta/g;
const WORD = /[A-Za-z]{4,}/g;
const NUMBER = /^\d+(?:\.\d+)?$/;

type TextContent = {
  type: "text";
  text: string;
};

type TableCell = {
  row: number;
  column: number;
  text: string;
};

type TableContent = {
  type: "table";
  cells: TableCell[];
};

type BlockContent = TextContent | TableContent;

type Block = {
  block_id: string;
  content: BlockContent;
};

type Page = {
  page_number: number;
  blocks: Block[];
};

type ParserArtifact = {
  pages: Page[];
};

function asArtifact(parser: unknown): ParserArtifact {
  if (
    typeof parser !== "object" ||
    parser === null ||
    !("pages" in parser) ||
    !Array.isArray((parser as { pages: unknown }).pages)
  ) {
    throw new TypeError("parser artifact must have a pages array");
  }
  return parser as ParserArtifact;
}

export function textRange(blockId: string, start: number, end: number): TextRange {
  return { block_id: blockId, start, end };
}

export function cellRange(blockId: string, row: number, column: number, end: number): TextRange {
  return {
    block_id: blockId,
    row,
    column,
    start: 0,
    end,
  };
}

export function citation(text: string, ...evidence: TextRange[]): Citation {
  return { kind: "citation", text, evidence: [...evidence] };
}

export function interpretation(value: string, passage: Citation): Interpretation {
  return { kind: "interpretation", value, passage };
}

function sampleEvery<T>(found: T[], limit: number): T[] {
  const step = Math.max(1, Math.floor(found.length / limit));
  const sampled: T[] = [];
  for (let i = 0; i < found.length && sampled.length < limit; i += step) {
    const item = found[i];
    if (item !== undefined) {
      sampled.push(item);
    }
  }
  return sampled;
}

export function textObservations(parser: unknown, limit: number): Observation[] {
  const artifact = asArtifact(parser);
  const found: Observation[] = [];

  for (const page of artifact.pages) {
    for (const block of page.blocks) {
      const content = block.content;
      if (content.type !== "text") continue;
      const text = content.text;
      const blockId = block.block_id;

      for (const match of text.matchAll(VALUE)) {
        const matchStart = match.index ?? 0;
        const before = text.slice(0, matchStart);
        const words = [...before.slice(-80).matchAll(WORD)].map((m) => m[0]);
        const traitWord = words.at(-1);
        const [, valueText, unitText] = match;
        if (traitWord === undefined || valueText === undefined || unitText === undefined) continue;
        const traitStart = before.lastIndexOf(traitWord);

        let lo = Math.max(0, matchStart - 60);
        while (lo > 0 && text[lo - 1] !== " ") lo -= 1;
        let hi = Math.min(text.length, (match.index ?? 0) + match[0].length + 40);
        while (hi < text.length && text[hi] !== " ") hi += 1;

        const valueStart = matchStart;
        const valueEnd = matchStart + valueText.length;
        const unitStart = matchStart + match[0].indexOf(unitText, valueText.length);
        const unitEnd = unitStart + unitText.length;

        const observation: Observation = {
          traitCode: interpretation(
            "body_mass",
            citation(text.slice(lo, hi), textRange(blockId, lo, hi)),
          ),
          verbatimTraitName: citation(
            traitWord,
            textRange(blockId, traitStart, traitStart + traitWord.length),
          ),
          verbatimTraitValue: citation(valueText, textRange(blockId, valueStart, valueEnd)),
          verbatimTraitUnit: citation(unitText, textRange(blockId, unitStart, unitEnd)),
        };

        const taxa = [...before.matchAll(TAXON)];
        const taxon = taxa.at(-1);
        if (taxon !== undefined) {
          const taxonStart = taxon.index ?? 0;
          observation.verbatimScientificName = citation(
            taxon[0],
            textRange(blockId, taxonStart, taxonStart + taxon[0].length),
          );
        }
        found.push(observation);
      }
    }
  }
  return sampleEvery(found, limit);
}

export function tableObservations(parser: unknown, limit: number): Observation[] {
  const artifact = asArtifact(parser);

  for (const page of artifact.pages) {
    for (const block of page.blocks) {
      const content = block.content;
      if (content.type !== "table") continue;

      const cells = new Map<string, TableCell>();
      for (const c of content.cells) {
        cells.set(`${c.row},${c.column}`, c);
      }
      const blockId = block.block_id;
      const found: Observation[] = [];

      const sorted = [...cells.entries()].sort(([ka], [kb]) => {
        const [ra, ca] = ka.split(",").map(Number);
        const [rb, cb] = kb.split(",").map(Number);
        return ra - rb || ca - cb;
      });

      for (const [key, cell] of sorted) {
        const [rowStr, colStr] = key.split(",");
        const row = Number(rowStr);
        const column = Number(colStr);
        const name = cells.get(`${row},0`);
        const header = cells.get(`0,${column}`);
        if (row < 1 || column < 1 || name === undefined || header === undefined) {
          continue;
        }
        if (!name.text.trim() || !header.text.trim()) continue;
        if (!NUMBER.test(cell.text) || cell.text === "0") continue;

        found.push({
          verbatimTraitName: citation(
            header.text,
            cellRange(blockId, 0, column, header.text.length),
          ),
          verbatimScientificName: citation(name.text, cellRange(blockId, row, 0, name.text.length)),
          verbatimTraitValue: citation(
            cell.text,
            cellRange(blockId, row, column, cell.text.length),
          ),
        });
      }
      if (found.length > 0) {
        return sampleEvery(found, limit);
      }
    }
  }
  return [];
}

export function findText(
  parser: unknown,
  needle: string,
  pageNum: number,
  after?: string | null,
): [string, number, number, string] {
  const artifact = asArtifact(parser);

  for (const item of artifact.pages) {
    if (item.page_number !== pageNum) continue;
    for (const block of item.blocks) {
      const content = block.content;
      if (content.type !== "text") continue;
      const text = content.text;
      const base = after ? text.indexOf(after) : 0;
      const start = text.indexOf(needle, Math.max(base, 0));
      if (start >= 0) {
        return [block.block_id, start, start + needle.length, text];
      }
    }
  }
  throw new Error(`${JSON.stringify(needle)} not found on page ${pageNum}`);
}

export function textCitation(
  parser: unknown,
  needle: string,
  pageNum: number,
  after?: string | null,
): Citation {
  const [blockId, start, end] = findText(parser, needle, pageNum, after);
  return citation(needle, textRange(blockId, start, end));
}

export function passageOf(
  parser: unknown,
  needle: string,
  pageNum: number,
  value: string,
): Interpretation {
  const [blockId, start, end, text] = findText(parser, needle, pageNum);
  let lo = Math.max(0, start - 70);
  while (lo > 0 && text[lo - 1] !== " ") lo -= 1;
  let hi = Math.min(text.length, end + 70);
  while (hi < text.length && text[hi] !== " ") hi += 1;
  return interpretation(value, citation(text.slice(lo, hi), textRange(blockId, lo, hi)));
}

export function tableCell(
  parser: unknown,
  pageNum: number,
  rowName: string,
  header: string,
): [Citation, Citation, Citation] {
  const artifact = asArtifact(parser);

  for (const item of artifact.pages) {
    if (item.page_number !== pageNum) continue;
    for (const block of item.blocks) {
      const content = block.content;
      if (content.type !== "table") continue;

      const cells = new Map<string, TableCell>();
      for (const c of content.cells) {
        cells.set(`${c.row},${c.column}`, c);
      }

      let rowNum: number | undefined;
      let colNum: number | undefined;
      for (const [key, v] of cells) {
        const [r, c] = key.split(",").map(Number);
        if (c === 0 && v.text === rowName) rowNum = r;
        if (r === 0 && v.text.startsWith(header)) colNum = c;
      }
      if (rowNum === undefined || colNum === undefined) {
        continue;
      }

      const blockId = block.block_id;
      const cite = (r: number, c: number): Citation => {
        const cell = cells.get(`${r},${c}`);
        if (cell === undefined) {
          throw new Error(`no cell ${r},${c} on page ${pageNum}`);
        }
        return citation(cell.text, cellRange(blockId, r, c, cell.text.length));
      };
      return [cite(rowNum, 0), cite(0, colNum), cite(rowNum, colNum)];
    }
  }
  throw new Error(`no table on page ${pageNum}`);
}

export function missingGlyphs(parser: unknown): Observation[] {
  const rows: [string, string][] = [
    ["Baboon", "Neurogenic"],
    ["Capybara", "Neurogenic"],
    ["Human", "Neuroepithelial"],
  ];
  const found: Observation[] = [];
  for (const [rowName, header] of rows) {
    const [taxon, trait, value] = tableCell(parser, 8, rowName, header);
    found.push({
      verbatimScientificName: taxon,
      verbatimTraitName: trait,
      verbatimTraitValue: value,
    });
  }
  return found;
}

export function showcase(parser: unknown): Observation[] {
  const found: Observation[] = [];

  const [taxon, trait, value] = tableCell(parser, 8, "Marmoset", "Cell-cycle");
  found.push({
    verbatimScientificName: taxon,
    verbatimTraitName: trait,
    verbatimTraitValue: value,
    verbatimTraitUnit: textCitation(parser, "hours", 11, "intermediary cell-cycle"),
    traitCode: passageOf(parser, "30 hours in marmoset", 11, "cell_cycle_length"),
    genus: {
      kind: "correction",
      citation: textCitation(parser, "marmoset", 11, "30 hours in "),
      interpretation: passageOf(parser, "marmoset", 11, "Callithrix"),
    },
  });

  const [, trait2, value2] = tableCell(parser, 8, "Marmoset", "Neurogenic");
  found.push({
    verbatimScientificName: textCitation(parser, "Callithrix jacchus", 2),
    verbatimTraitName: trait2,
    verbatimTraitValue: value2,
    traitCode: passageOf(parser, "neurogenic period using mouse/marmoset", 4, "neurogenic_period"),
  });

  const [taxon3, trait3, value3] = tableCell(parser, 8, "Gorilla", "Neurogenic");
  found.push({
    verbatimScientificName: taxon3,
    verbatimTraitName: trait3,
    verbatimTraitValue: value3,
    traitCode: passageOf(
      parser,
      "based on regression against gestation period",
      8,
      "neurogenic_period",
    ),
  });

  found.push({
    verbatimScientificName: textCitation(parser, "Mus musculus", 11),
    verbatimTraitName: textCitation(parser, "brain weight", 2),
    verbatimTraitValue: textCitation(parser, "9", 11, "gestation week (GW)"),
    verbatimTraitUnit: textCitation(parser, "GW", 11, "gestation week ("),
  });

  found.push(...missingGlyphs(parser));
  return found;
}

// Four rows for manual QA of range soft fallbacks in the inspector. Citations come from page 8
// of the PLOS fixture table. Row 1 has bounds only. Row 2 adds a single cited value as well.
export function rangeValueObservations(parser: unknown): Observation[] {
  const [marmoset, traitCycle, meanCell] = tableCell(parser, 8, "Marmoset", "Cell-cycle");
  const [, traitNeuro, neuroCell] = tableCell(parser, 8, "Marmoset", "Neurogenic");
  const [, , baboonNeuro] = tableCell(parser, 8, "Baboon", "Neurogenic");
  const [gorilla, traitG, gorillaNeuro] = tableCell(parser, 8, "Gorilla", "Neurogenic");

  return [
    {
      verbatimScientificName: marmoset,
      verbatimTraitName: traitCycle,
      measurementValueMin: meanCell,
      measurementValueMax: neuroCell,
    },
    {
      verbatimScientificName: marmoset,
      verbatimTraitName: traitCycle,
      verbatimTraitValue: meanCell,
      measurementValueMin: baboonNeuro,
      measurementValueMax: gorillaNeuro,
    },
    {
      verbatimScientificName: marmoset,
      verbatimTraitName: traitNeuro,
      measurementValueMin: neuroCell,
    },
    {
      verbatimScientificName: gorilla,
      verbatimTraitName: traitG,
      measurementValueMax: gorillaNeuro,
    },
  ];
}

export function exampleWarnings(index: number): string {
  const example = EXAMPLE_WARNINGS[index];
  if (example !== undefined) return example[0];
  return index % 4 === 3 ? "not_verified:scientificName" : "";
}

export function exampleFields(index: number): Partial<EtsRow> {
  const example = EXAMPLE_WARNINGS[index];
  return example === undefined ? {} : { ...example[1] };
}

function citationText(field: unknown): string {
  if (
    typeof field === "object" &&
    field !== null &&
    "text" in field &&
    typeof (field as { text: unknown }).text === "string"
  ) {
    return (field as { text: string }).text;
  }
  throw new TypeError("observation field is not a citation");
}

export function etsRows(
  observations: Observation[],
  checksum: string,
  bibliographicCitation: string | null = FIXTURE_BIBLIOGRAPHIC_CITATION,
): Schemas["EtsRowsResponse"] {
  const rows: EtsRow[] = [];

  for (let index = 0; index < observations.length; index++) {
    const observation = observations[index];
    if (observation === undefined) continue;
    const row: EtsRow = {
      measurementID: String(index + 1),
      verbatimTraitName: citationText(observation.verbatimTraitName),
      references: checksum,
      warnings: exampleWarnings(index),
    };
    Object.assign(row, exampleFields(index));

    if (observation.verbatimTraitValue != null) {
      row.verbatimTraitValue = citationText(observation.verbatimTraitValue);
    }
    if ("verbatimScientificName" in observation) {
      const name = citationText(observation.verbatimScientificName);
      row.verbatimScientificName = name;
      row.scientificName = name;
    }
    if ("verbatimTraitUnit" in observation) {
      row.verbatimTraitUnit = citationText(observation.verbatimTraitUnit);
    }
    if (observation.measurementValueMin != null) {
      row.measurementValue_min = citationText(observation.measurementValueMin);
    }
    if (observation.measurementValueMax != null) {
      row.measurementValue_max = citationText(observation.measurementValueMax);
    }

    // No traitID / traitName / traitValue: that standardization layer is not supported yet.
    rows.push(row);
  }
  return { ...datasetMetadata(bibliographicCitation), rows };
}

export function buildExtraction(
  observations: Observation[],
  bibliographicCitation: string | null = FIXTURE_BIBLIOGRAPHIC_CITATION,
): Schemas["ExtractionArtifact"] {
  return {
    schema_version: "2",
    extractor: "default",
    extractor_version: "2",
    observations,
    bibliographicCitation,
  };
}

export function buildEts(
  observations: Observation[],
  checksum: string,
  bibliographicCitation: string | null = FIXTURE_BIBLIOGRAPHIC_CITATION,
): Schemas["EtsRowsResponse"] {
  return etsRows(observations, checksum, bibliographicCitation);
}

export function buildResults(
  parser: unknown,
  checksum: string,
  bibliographicCitation: string | null = FIXTURE_BIBLIOGRAPHIC_CITATION,
): {
  extraction: Schemas["ExtractionArtifact"];
  ets: Schemas["EtsRowsResponse"];
} {
  const observations: Observation[] = [
    ...showcase(parser),
    ...tableObservations(parser, 6),
    ...textObservations(parser, 3),
  ];
  return {
    extraction: buildExtraction(observations, bibliographicCitation),
    ets: buildEts(observations, checksum, bibliographicCitation),
  };
}

export function buildRangeResults(
  parser: unknown,
  checksum: string,
  bibliographicCitation: string | null = FIXTURE_BIBLIOGRAPHIC_CITATION,
): {
  extraction: Schemas["ExtractionArtifact"];
  ets: Schemas["EtsRowsResponse"];
} {
  const observations = rangeValueObservations(parser);
  return {
    extraction: buildExtraction(observations, bibliographicCitation),
    ets: buildEts(observations, checksum, bibliographicCitation),
  };
}
