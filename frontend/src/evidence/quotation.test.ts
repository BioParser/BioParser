import { describe, expect, it } from "vitest";
import {
  buildQuotation,
  codePointOffsets,
  EvidenceMismatchError,
  evidenceKey,
  indexTextBlocks,
  type Observation,
  type ParserArtifact,
} from "./quotation";

const BOX = { x0: 0.1, y0: 0.2, x1: 0.9, y1: 0.3 };

const PARSER: ParserArtifact = {
  schema_version: "2",
  checksum: "abc",
  parser: { name: "mineru", version: "1", configuration: {} },
  problems: [],
  pages: [
    {
      page_number: 1,
      width: 612,
      height: 792,
      blocks: [
        {
          block_id: "b0",
          order: 0,
          kind: "text",
          role: "body",
          content: { type: "text", text: "Mus musculus weighed 12.5 kg" },
          bbox: BOX,
        },
        {
          block_id: "b1",
          order: 1,
          kind: "text",
          role: "body",
          content: { type: "text", text: "𝑀 = 12.5 kg" },
          bbox: null,
        },
        {
          block_id: "b2",
          order: 2,
          kind: "table",
          role: "body",
          content: { type: "table", cells: [] },
        },
      ],
    },
    {
      page_number: 2,
      width: 612,
      height: 792,
      blocks: [
        {
          block_id: "b3",
          order: 3,
          kind: "text",
          role: "body",
          content: { type: "text", text: "The mean was 1" },
          bbox: BOX,
        },
        {
          block_id: "b4",
          order: 4,
          kind: "text",
          role: "body",
          content: { type: "text", text: "4 g in adults" },
          bbox: BOX,
        },
      ],
    },
  ],
};

const BLOCKS = indexTextBlocks(PARSER);

function citation(text: string, ...evidence: [string, number, number][]) {
  return {
    kind: "citation" as const,
    text,
    evidence: evidence.map(([block_id, start, end]) => ({ block_id, start, end })),
  };
}

function observation(
  value: ReturnType<typeof citation>,
  unit: ReturnType<typeof citation>,
): Observation {
  return {
    traitCode: { kind: "interpretation", value: "body_mass", passage: value },
    verbatimTraitName: value,
    verbatimScientificName: value,
    verbatimTraitValue: value,
    verbatimTraitUnit: unit,
  };
}

describe("indexTextBlocks", () => {
  it("indexes text blocks with their page and keeps a missing bbox as null", () => {
    expect(BLOCKS.get("b0")).toEqual({
      blockId: "b0",
      pageNumber: 1,
      text: "Mus musculus weighed 12.5 kg",
      bbox: BOX,
      lines: [],
    });
    expect(BLOCKS.get("b1")?.bbox).toBeNull();
    expect(BLOCKS.get("b3")?.pageNumber).toBe(2);
  });

  it("leaves out table blocks", () => {
    expect(BLOCKS.has("b2")).toBe(false);
  });

  it("indexes table cells using cell bbox when present and table bbox as fallback", () => {
    const cellBox = { x0: 0.2, y0: 0.4, x1: 0.4, y1: 0.45 };
    const tablePaper: ParserArtifact = {
      ...PARSER,
      pages: [
        {
          page_number: 1,
          width: 612,
          height: 792,
          blocks: [
            {
              block_id: "t0",
              order: 0,
              kind: "table",
              role: "body",
              bbox: BOX,
              content: {
                type: "table",
                cells: [
                  { row: 0, column: 0, text: "12.5 g", rowspan: 1, colspan: 1, bbox: cellBox },
                  { row: 1, column: 0, text: "14.2 g", rowspan: 1, colspan: 1, bbox: null },
                ],
              },
            },
          ],
        },
      ],
    };
    const indexed = indexTextBlocks(tablePaper);
    expect(indexed.get(evidenceKey("t0", 0, 0))).toEqual({
      blockId: "t0#r0c0",
      pageNumber: 1,
      text: "12.5 g",
      bbox: cellBox,
      lines: [],
    });
    expect(indexed.get(evidenceKey("t0", 1, 0))?.bbox).toEqual(BOX);

    const obs: Observation = {
      verbatimTraitName: {
        kind: "citation",
        text: "12.5",
        evidence: [{ block_id: "t0", row: 0, column: 0, start: 0, end: 4 }],
      },
      verbatimTraitValue: {
        kind: "citation",
        text: "12.5",
        evidence: [{ block_id: "t0", row: 0, column: 0, start: 0, end: 4 }],
      },
      verbatimTraitUnit: {
        kind: "citation",
        text: "g",
        evidence: [{ block_id: "t0", row: 0, column: 0, start: 5, end: 6 }],
      },
    };
    const [quoted] = buildQuotation(obs, indexed);
    expect(quoted?.bbox).toEqual(cellBox);
    expect(quoted?.segments).toEqual([
      { text: "12.5", mark: "value" },
      { text: " ", mark: null },
      { text: "g", mark: "unit" },
    ]);
    const [fieldQuoted] = buildQuotation(obs, indexed, "verbatimTraitUnit");
    expect(fieldQuoted?.blockId).toBe("t0#r0c0");
    expect(fieldQuoted?.segments).toEqual([
      { text: "12.5 ", mark: null },
      { text: "g", mark: "field" },
    ]);
    // Two sources in the same table must still select their respective cells.
    obs.genus = {
      kind: "correction",
      citation: obs.verbatimTraitName,
      interpretation: {
        kind: "interpretation",
        value: "corrected",
        passage: {
          kind: "citation",
          text: "14.2",
          evidence: [{ block_id: "t0", row: 1, column: 0, start: 0, end: 4 }],
        },
      },
    };
    expect(
      buildQuotation(obs, indexed, "genus").map((block) => [block.blockId, block.segments]),
    ).toEqual([
      [
        "t0#r0c0",
        [
          { text: "12.5", mark: "field" },
          { text: " g", mark: null },
        ],
      ],
      [
        "t0#r1c0",
        [
          { text: "14.2", mark: "passage" },
          { text: " g", mark: null },
        ],
      ],
    ]);
  });

  it("highlights a hit inside a cell from that cell's glyph lines", () => {
    const cellBox = { x0: 0.2, y0: 0.4, x1: 0.5, y1: 0.5 };
    const tablePaper: ParserArtifact = {
      ...PARSER,
      pages: [
        {
          page_number: 1,
          width: 612,
          height: 792,
          blocks: [
            {
              block_id: "t0",
              order: 0,
              kind: "table",
              role: "body",
              bbox: BOX,
              content: {
                type: "table",
                cells: [
                  {
                    row: 0,
                    column: 0,
                    text: "12.5 g",
                    rowspan: 1,
                    colspan: 1,
                    bbox: cellBox,
                    lines: [
                      {
                        start: 0,
                        end: 6,
                        y0: 0.41,
                        y1: 0.46,
                        x0: [0.2, 0.24, 0.28, 0.32, null, 0.4],
                        x1: [0.24, 0.28, 0.32, 0.36, null, 0.44],
                      },
                    ],
                  },
                ],
              },
            },
          ],
        },
      ],
    };
    const value = {
      kind: "citation" as const,
      text: "12.5",
      evidence: [{ block_id: "t0", row: 0, column: 0, start: 0, end: 4 }],
    };
    const obs: Observation = {
      verbatimTraitName: value,
      verbatimTraitValue: value,
    };
    const [quoted] = buildQuotation(obs, indexTextBlocks(tablePaper));
    expect(quoted?.highlights).toEqual([
      { mark: "value", bbox: { x0: 0.2, y0: 0.41, x1: 0.36, y1: 0.46 } },
    ]);
  });
});

describe("codePointOffsets", () => {
  it("counts a character outside the BMP as two UTF-16 units", () => {
    expect(codePointOffsets("a𝑀b")).toEqual([0, 1, 3, 4]);
  });
});

describe("buildQuotation", () => {
  it("marks the value and the unit in one block", () => {
    const quotation = buildQuotation(
      observation(citation("12.5", ["b0", 21, 25]), citation("kg", ["b0", 26, 28])),
      BLOCKS,
    );
    expect(quotation).toEqual([
      {
        blockId: "b0",
        pageNumber: 1,
        bbox: BOX,
        segments: [
          { text: "Mus musculus weighed ", mark: null },
          { text: "12.5", mark: "value" },
          { text: " ", mark: null },
          { text: "kg", mark: "unit" },
        ],
        highlights: [],
      },
    ]);
  });

  it("converts code point ranges for text outside the BMP", () => {
    // "𝑀" is one code point and two UTF-16 units, so a plain slice would be off by one.
    const [block] = buildQuotation(
      observation(citation("12.5", ["b1", 4, 8]), citation("kg", ["b1", 9, 11])),
      BLOCKS,
    );
    expect(block?.segments).toEqual([
      { text: "𝑀 = ", mark: null },
      { text: "12.5", mark: "value" },
      { text: " ", mark: null },
      { text: "kg", mark: "unit" },
    ]);
  });

  it("shows both blocks of a value that continues into a second block", () => {
    const quotation = buildQuotation(
      observation(citation("14", ["b3", 13, 14], ["b4", 0, 1]), citation("g", ["b4", 2, 3])),
      BLOCKS,
    );
    expect(quotation.map((block) => [block.blockId, block.pageNumber])).toEqual([
      ["b3", 2],
      ["b4", 2],
    ]);
    expect(quotation[0]?.segments).toEqual([
      { text: "The mean was ", mark: null },
      { text: "1", mark: "value" },
    ]);
    expect(quotation[1]?.segments).toEqual([
      { text: "4", mark: "value" },
      { text: " ", mark: null },
      { text: "g", mark: "unit" },
      { text: " in adults", mark: null },
    ]);
  });

  it("does not show the unit's block when the unit is in another block", () => {
    const quotation = buildQuotation(
      observation(citation("12.5", ["b0", 21, 25]), citation("g", ["b4", 2, 3])),
      BLOCKS,
    );
    expect(quotation.map((block) => block.blockId)).toEqual(["b0"]);
    expect(quotation[0]?.segments.some((segment) => segment.mark === "unit")).toBe(false);
  });

  it("keeps the value marked where the unit overlaps it", () => {
    const [block] = buildQuotation(
      observation(citation("12.5", ["b0", 21, 25]), citation("5 kg", ["b0", 24, 28])),
      BLOCKS,
    );
    expect(block?.segments.slice(1)).toEqual([
      { text: "12.5", mark: "value" },
      { text: " kg", mark: "unit" },
    ]);
  });

  it("keeps a block with no bbox", () => {
    const [block] = buildQuotation(
      observation(citation("12.5", ["b1", 4, 8]), citation("kg", ["b1", 9, 11])),
      BLOCKS,
    );
    expect(block?.bbox).toBeNull();
  });

  it("refuses evidence in a block the parser artifact does not have", () => {
    expect(() =>
      buildQuotation(
        observation(citation("12.5", ["b9", 0, 4]), citation("kg", ["b9", 5, 7])),
        BLOCKS,
      ),
    ).toThrow(EvidenceMismatchError);
  });

  it("refuses a range past the end of the block", () => {
    expect(() =>
      buildQuotation(
        observation(citation("12.5", ["b0", 26, 40]), citation("kg", ["b0", 26, 28])),
        BLOCKS,
      ),
    ).toThrow(EvidenceMismatchError);
  });
});

// Glyph edges for one line of text: each character is 0.02 wide from x = 0.1, and a space
// has no ink. Indexes are code points, as in the parser artifact.
function left(index: number): number {
  return 0.1 + index * 0.02;
}

function right(index: number): number {
  return left(index) + 0.02;
}

function line(text: string, start: number, end: number, y0: number) {
  const chars = [...text].slice(start, end);
  return {
    start,
    end,
    y0,
    y1: y0 + 0.05,
    x0: chars.map((char, i) => (char === " " ? null : left(start + i))),
    x1: chars.map((char, i) => (char === " " ? null : right(start + i))),
  };
}

function textBlock(blockId: string, text: string, lines: ReturnType<typeof line>[]) {
  return {
    block_id: blockId,
    order: 0,
    kind: "text" as const,
    role: "body" as const,
    content: { type: "text" as const, text, lines },
    bbox: BOX,
  };
}

const ONE_LINE = "Mus musculus weighed 12.5 kg";
const TWO_LINES = "means were 12.5 to 14.0 g";
const NON_BMP = "\u{1d440} = 12.5 kg";

const GLYPHS = indexTextBlocks({
  schema_version: "2",
  checksum: "abc",
  parser: { name: "mineru", version: "2", configuration: {} },
  pages: [
    {
      page_number: 1,
      width: 612,
      height: 792,
      blocks: [
        textBlock("g0", ONE_LINE, [line(ONE_LINE, 0, 28, 0.2)]),
        // The line breaks after "to ": the value 12.5 to 14.0 is on both lines.
        textBlock("g1", TWO_LINES, [line(TWO_LINES, 0, 19, 0.2), line(TWO_LINES, 19, 25, 0.3)]),
        textBlock("g2", NON_BMP, [line(NON_BMP, 0, 11, 0.5)]),
      ],
    },
  ],
});

describe("buildQuotation highlights", () => {
  it("marks a selected citation on a page outside the measurement", () => {
    const obs = observation(citation("12.5", ["b0", 21, 25]), citation("kg", ["b0", 26, 28]));
    obs.lifeStage = citation("adults", ["b4", 7, 13]);
    const blocks = buildQuotation(obs, BLOCKS, "lifeStage");
    expect(blocks.map((block) => [block.blockId, block.pageNumber])).toEqual([["b4", 2]]);
    expect(blocks[0]?.segments).toEqual([
      { text: "4 g in ", mark: null },
      { text: "adults", mark: "field" },
    ]);
  });

  it("marks an interpretation's passage in both quotation and PDF glyph boxes", () => {
    const obs = observation(citation("12.5", ["g0", 21, 25]), citation("kg", ["g0", 26, 28]));
    obs.scientificName = {
      kind: "interpretation",
      value: "Mus musculus",
      passage: citation("Mus musculus", ["g0", 0, 12]),
    };
    const [block] = buildQuotation(obs, GLYPHS, "scientificName");
    expect(block?.segments[0]).toEqual({ text: "Mus musculus", mark: "passage" });
    expect(block?.highlights).toEqual([
      { mark: "passage", bbox: { x0: left(0), y0: 0.2, x1: right(11), y1: 0.25 } },
    ]);
  });

  it("marks a correction's token over its wider passage, retaining both in PDF highlights", () => {
    const obs = observation(citation("12.5", ["g0", 21, 25]), citation("kg", ["g0", 26, 28]));
    obs.genus = {
      kind: "correction",
      citation: citation("Mus", ["g0", 0, 3]),
      interpretation: {
        kind: "interpretation",
        value: "Mus",
        passage: citation("Mus musculus", ["g0", 0, 12]),
      },
    };
    const [block] = buildQuotation(obs, GLYPHS, "genus");
    expect(block?.segments.slice(0, 2)).toEqual([
      { text: "Mus", mark: "field" },
      { text: " musculus", mark: "passage" },
    ]);
    expect(block?.highlights.map((highlight) => highlight.mark)).toEqual(["field", "passage"]);
  });

  it("includes both correction sources when they are on different pages", () => {
    const obs = observation(citation("12.5", ["b0", 21, 25]), citation("kg", ["b0", 26, 28]));
    obs.genus = {
      kind: "correction",
      citation: citation("Mus", ["b0", 0, 3]),
      interpretation: {
        kind: "interpretation",
        value: "Mus",
        passage: citation("adults", ["b4", 7, 13]),
      },
    };
    expect(buildQuotation(obs, BLOCKS, "genus").map((block) => block.pageNumber)).toEqual([1, 2]);
  });

  it("returns no quotation for an absent field and rejects broken field ranges", () => {
    const obs = observation(citation("12.5", ["b0", 21, 25]), citation("kg", ["b0", 26, 28]));
    expect(buildQuotation(obs, BLOCKS, "sex")).toEqual([]);
    obs.sex = citation("bad", ["b4", 10, 100]);
    expect(() => buildQuotation(obs, BLOCKS, "sex")).toThrow(EvidenceMismatchError);
    obs.sex = citation("bad", ["missing", 0, 3]);
    expect(() => buildQuotation(obs, BLOCKS, "sex")).toThrow(EvidenceMismatchError);
  });

  it("boxes the value and the unit on one line", () => {
    const [block] = buildQuotation(
      observation(citation("12.5", ["g0", 21, 25]), citation("kg", ["g0", 26, 28])),
      GLYPHS,
    );
    expect(block?.highlights).toEqual([
      { mark: "value", bbox: { x0: left(21), y0: 0.2, x1: right(24), y1: 0.25 } },
      { mark: "unit", bbox: { x0: left(26), y0: 0.2, x1: right(27), y1: 0.25 } },
    ]);
  });

  it("boxes a value over a line break once on each line", () => {
    const [block] = buildQuotation(
      observation(citation("12.5 to 14.0", ["g1", 11, 23]), citation("g", ["g1", 24, 25])),
      GLYPHS,
    );
    expect(block?.highlights).toEqual([
      { mark: "value", bbox: { x0: left(11), y0: 0.2, x1: right(17), y1: 0.25 } },
      { mark: "value", bbox: { x0: left(19), y0: 0.3, x1: right(22), y1: 0.35 } },
      { mark: "unit", bbox: { x0: left(24), y0: 0.3, x1: right(24), y1: 0.35 } },
    ]);
  });

  it("keeps the value's box where the unit overlaps it", () => {
    const [block] = buildQuotation(
      observation(citation("12.5", ["g0", 21, 25]), citation("5 kg", ["g0", 24, 28])),
      GLYPHS,
    );
    expect(block?.highlights).toEqual([
      { mark: "value", bbox: { x0: left(21), y0: 0.2, x1: right(24), y1: 0.25 } },
      { mark: "unit", bbox: { x0: left(26), y0: 0.2, x1: right(27), y1: 0.25 } },
    ]);
  });

  it("reads the glyph edges by code point after a character outside the BMP", () => {
    const [block] = buildQuotation(
      observation(citation("12.5", ["g2", 4, 8]), citation("kg", ["g2", 9, 11])),
      GLYPHS,
    );
    expect(block?.segments.map((segment) => segment.text)).toEqual([
      "\u{1d440} = ",
      "12.5",
      " ",
      "kg",
    ]);
    expect(block?.highlights.map((highlight) => highlight.bbox.x0)).toEqual([left(4), left(9)]);
  });

  it("draws no box for a marked range with no ink", () => {
    const [block] = buildQuotation(
      observation(citation("12.5", ["g0", 21, 25]), citation(" ", ["g0", 25, 26])),
      GLYPHS,
    );
    expect(block?.highlights.map((highlight) => highlight.mark)).toEqual(["value"]);
  });

  it("draws no box in a block of schema 1, which has no lines", () => {
    const [block] = buildQuotation(
      observation(citation("12.5", ["b0", 21, 25]), citation("kg", ["b0", 26, 28])),
      BLOCKS,
    );
    expect(block?.highlights).toEqual([]);
    expect(block?.bbox).toEqual(BOX);
  });
});
