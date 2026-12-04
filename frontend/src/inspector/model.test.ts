import { describe, expect, it } from "vitest";
import type { Observation } from "../api/client";
import type { Artifact, Block } from "./model";
import { indexBlocks, piecesOf, resolveObservation, sliceOf } from "./model";

const block: Block = {
  block_id: "b0",
  order: 0,
  kind: "text",
  role: "body",
  bbox: { x0: 0.1, y0: 0.2, x1: 0.4, y1: 0.3 },
  content: { type: "text", text: "Mus musculus weighed 12.5 kg" },
};

const artifact = {
  schema_version: "2",
  pages: [{ page_number: 3, width: 100, height: 200, blocks: [block] }],
} as Artifact;

describe("indexBlocks", () => {
  it("keeps the first page a block id appears on", () => {
    const blocks = indexBlocks(artifact);
    expect(blocks.get("b0")?.pageNumber).toBe(3);
  });
});

describe("sliceOf", () => {
  it("slices by code point", () => {
    expect(sliceOf(block, { block_id: "b0", start: 0, end: 12 })).toBe("Mus musculus");
  });

  it("returns null for a text range on a table block", () => {
    const table = {
      ...block,
      content: { type: "table", cells: [] },
    } as Block;
    expect(sliceOf(table, { block_id: "b0", start: 0, end: 1 })).toBeNull();
  });
});

describe("piecesOf", () => {
  it("hides the text outside the context of a mark", () => {
    const pieces = piecesOf(
      "abcdefghij",
      [{ start: 4, end: 6, field: "verbatimTraitValue" }],
      1,
      false,
    );
    const marked = pieces.find((piece) => piece.kind === "text" && piece.fields.length > 0);
    expect(marked).toMatchObject({ text: "ef", fields: ["verbatimTraitValue"], token: true });
    expect(pieces.some((piece) => piece.kind === "gap")).toBe(true);
  });

  it("shows the whole text when expanded", () => {
    const pieces = piecesOf("abcd", [{ start: 0, end: 1, field: "verbatimTraitName" }], 0, true);
    expect(pieces.some((piece) => piece.kind === "gap")).toBe(false);
  });
});

describe("resolveObservation", () => {
  it("turns a citation into a field and a block box when glyphs are missing", () => {
    const resolved = resolveObservation(
      {
        verbatimTraitValue: {
          kind: "citation",
          text: "12.5",
          evidence: [{ block_id: "b0", start: 21, end: 25 }],
        },
      } as unknown as Observation,
      indexBlocks(artifact),
    );
    expect(resolved.fields.map((field) => field.key)).toEqual(["verbatimTraitValue"]);
    expect(resolved.targets[0]).toMatchObject({
      field: "verbatimTraitValue",
      pageNumber: 3,
      text: "12.5",
      quality: "block",
    });
  });

  it("skips a citation whose block is not in the parse", () => {
    const resolved = resolveObservation(
      {
        verbatimTraitName: {
          kind: "citation",
          text: "mass",
          evidence: [{ block_id: "missing", start: 0, end: 4 }],
        },
      } as unknown as Observation,
      indexBlocks(artifact),
    );
    expect(resolved.fields).toHaveLength(1);
    expect(resolved.targets).toHaveLength(0);
  });

  it("boxes the cited characters when the block has glyph edges", () => {
    const withLines: Block = {
      ...block,
      content: {
        type: "text",
        text: "ab 12",
        lines: [
          {
            start: 0,
            end: 5,
            y0: 0.2,
            y1: 0.3,
            x0: [0.1, 0.2, null, 0.4, 0.5],
            x1: [0.2, 0.3, null, 0.5, 0.6],
          },
        ],
      },
    } as Block;
    const resolved = resolveObservation(
      valueObservation("12", { block_id: "b0", start: 3, end: 5 }),
      new Map([["b0", { block: withLines, pageNumber: 3 }]]),
    );
    expect(resolved.targets[0]).toMatchObject({
      quality: "glyph",
      boxes: [{ x0: 0.4, y0: 0.2, x1: 0.6, y1: 0.3 }],
    });
  });

  it("falls back to no box for a block without a position", () => {
    const loose = { ...block, bbox: null } as Block;
    const resolved = resolveObservation(
      valueObservation("12.5", { block_id: "b0", start: 21, end: 25 }),
      new Map([["b0", { block: loose, pageNumber: 3 }]]),
    );
    expect(resolved.targets[0]).toMatchObject({ quality: "none", boxes: [] });
  });

  it("reads the cited text by code point after a character outside the BMP", () => {
    const emoji = {
      ...block,
      content: { type: "text", text: "\u{1F42D} 12.5 kg" },
    } as Block;
    const resolved = resolveObservation(
      valueObservation("12.5", { block_id: "b0", start: 2, end: 6 }),
      new Map([["b0", { block: emoji, pageNumber: 3 }]]),
    );
    expect(resolved.targets[0]?.text).toBe("12.5");
  });

  it("points a cell citation at the cell and keeps the cell box", () => {
    const table = {
      ...block,
      content: {
        type: "table",
        cells: [
          {
            row: 1,
            column: 2,
            text: "12.5",
            rowspan: 1,
            colspan: 1,
            bbox: { x0: 0.5, y0: 0.5, x1: 0.6, y1: 0.55 },
          },
        ],
      },
    } as Block;
    const resolved = resolveObservation(
      valueObservation("12.5", {
        block_id: "b0",
        row: 1,
        column: 2,
        start: 0,
        end: 4,
      }),
      new Map([["b0", { block: table, pageNumber: 3 }]]),
    );
    expect(resolved.targets[0]).toMatchObject({
      quality: "cell",
      text: "12.5",
      boxes: [{ x0: 0.5, y0: 0.5, x1: 0.6, y1: 0.55 }],
    });
  });

  it("marks an interpretation's passage and keeps its reading", () => {
    const resolved = resolveObservation(
      {
        traitName: {
          kind: "interpretation",
          value: "body_mass",
          passage: { text: "weighed 12.5 kg", evidence: [{ block_id: "b0", start: 14, end: 29 }] },
        },
      } as unknown as Observation,
      indexBlocks(artifact),
    );
    expect(resolved.fields[0]).toMatchObject({
      key: "traitName",
      reading: "body_mass",
    });
    expect(resolved.targets[0]).toMatchObject({ passage: true });
  });

  it("keeps a correction's printed token and the passage behind it", () => {
    const resolved = resolveObservation(
      {
        genus: {
          kind: "correction",
          citation: {
            kind: "citation",
            text: "marmoset",
            evidence: [{ block_id: "b0", start: 0, end: 3 }],
          },
          interpretation: {
            kind: "interpretation",
            value: "Callithrix",
            passage: {
              kind: "citation",
              text: "Mus musculus",
              evidence: [{ block_id: "b0", start: 0, end: 12 }],
            },
          },
        },
      } as unknown as Observation,
      indexBlocks(artifact),
    );
    expect(resolved.fields[0]).toMatchObject({
      key: "genus",
      label: "Genus (corrected)",
      reading: "Callithrix",
    });
    expect(resolved.targets.map((target) => target.passage)).toEqual([false, true]);
  });

  it("maps class and the measurement bounds onto the ETS column names", () => {
    const resolved = resolveObservation(
      {
        taxonClass: {
          kind: "citation",
          text: "Mammalia",
          evidence: [{ block_id: "b0", start: 0, end: 3 }],
        },
        measurementValueMin: {
          kind: "citation",
          text: "1",
          evidence: [{ block_id: "b0", start: 4, end: 5 }],
        },
        measurementValueMax: {
          kind: "citation",
          text: "2",
          evidence: [{ block_id: "b0", start: 6, end: 7 }],
        },
      } as unknown as Observation,
      indexBlocks(artifact),
    );
    expect(resolved.fields.map((field) => field.key)).toEqual([
      "class",
      "measurementValue_min",
      "measurementValue_max",
    ]);
    expect(resolved.targets.map((target) => target.field)).toEqual([
      "class",
      "measurementValue_min",
      "measurementValue_max",
    ]);
  });
});

function valueObservation(text: string, evidence: Record<string, unknown>): Observation {
  return {
    verbatimTraitValue: { kind: "citation", text, evidence: [evidence] },
  } as unknown as Observation;
}
