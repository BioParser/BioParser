import { describe, expect, it } from "vitest";
import { pickAt } from "./Overlays";
import type { Page } from "./parserBlocks";

const page = {
  page_number: 1,
  blocks: [
    {
      block_id: "wide",
      bbox: { x0: 0, y0: 0, x1: 1, y1: 1 },
      content: { type: "text", text: "page" },
    },
    {
      block_id: "table",
      bbox: { x0: 0.2, y0: 0.2, x1: 0.6, y1: 0.6 },
      content: {
        type: "table",
        cells: [{ row: 0, column: 1, text: "12", bbox: { x0: 0.4, y0: 0.4, x1: 0.5, y1: 0.5 } }],
      },
    },
  ],
} as Page;

describe("pickAt", () => {
  it("picks the smallest block under the point", () => {
    expect(pickAt(page, 0.3, 0.3, false)).toEqual({ blockId: "table", cell: null });
    expect(pickAt(page, 0.05, 0.05, false)).toEqual({ blockId: "wide", cell: null });
  });

  it("picks the table cell when cells are on", () => {
    expect(pickAt(page, 0.45, 0.45, true)).toEqual({
      blockId: "table",
      cell: { row: 0, column: 1 },
    });
  });

  it("returns null when the point hits nothing", () => {
    expect(pickAt(page, 2, 2, true)).toBeNull();
  });
});
