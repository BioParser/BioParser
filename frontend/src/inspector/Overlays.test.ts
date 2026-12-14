import { describe, expect, it } from "vitest";
import { glyphPathData, pickAt } from "./Overlays";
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

describe("glyphPathData", () => {
  it("packs text and table glyph boxes into one compound SVG path string", () => {
    const densePage = {
      page_number: 1,
      blocks: [
        {
          block_id: "b1",
          content: {
            type: "text",
            text: "ab",
            lines: [
              {
                text: "ab",
                y0: 0.1,
                y1: 0.2,
                x0: [0.1, null, 0.3, 0.4, 0.6, Number.NaN],
                x1: [0.2, null, 0.4, 0.4, 0.5, 0.7],
              },
            ],
          },
        },
        {
          block_id: "t1",
          content: {
            type: "table",
            cells: [
              {
                row: 0,
                column: 0,
                text: "1",
                lines: [
                  {
                    text: "1",
                    y0: 0.5,
                    y1: 0.6,
                    x0: [0.5],
                    x1: [0.55],
                    glyph_y0: [0.51],
                    glyph_y1: [0.59],
                  },
                ],
              },
            ],
          },
        },
      ],
    } as unknown as Page;

    expect(glyphPathData(densePage)).toBe(
      "M0.1 0.1H0.2V0.2H0.1ZM0.3 0.1H0.4V0.2H0.3ZM0.5 0.51H0.55V0.59H0.5Z",
    );
  });
});
