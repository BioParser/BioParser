import { describe, expect, it } from "vitest";
import { rowsInView } from "./TableGrid";

describe("rowsInView", () => {
  it("includes the origin row of a span that covers a shown row", () => {
    const cells = [{ row: 0, rowspan: 4 }];
    expect(rowsInView(cells, [2], 6)).toEqual([0, 1, 2]);
  });

  it("leaves a window alone when no span reaches into it from outside", () => {
    const cells = [
      { row: 0, rowspan: 1 },
      { row: 2, rowspan: 1 },
    ];
    expect(rowsInView(cells, [2, 3], 6)).toEqual([2, 3]);
  });
});
