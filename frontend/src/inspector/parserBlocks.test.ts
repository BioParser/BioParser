import { describe, expect, it } from "vitest";
import type { Artifact, Block } from "./parserBlocks";
import { indexBlocks, sliceOf } from "./parserBlocks";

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
