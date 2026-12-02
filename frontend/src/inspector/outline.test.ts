import { describe, expect, it } from "vitest";
import { outlineStyle } from "./outline";

const BOX = { x0: 0.1, y0: 0.25, x1: 0.6, y1: 0.3 };

describe("outlineStyle", () => {
  it("places a normalized box in percentages of the page", () => {
    expect(outlineStyle(BOX)).toEqual({ left: "10%", top: "25%", width: "50%", height: "5%" });
  });
});
