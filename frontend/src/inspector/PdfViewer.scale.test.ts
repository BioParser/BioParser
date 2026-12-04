import { describe, expect, it } from "vitest";
import { bitmapScale } from "./PdfViewer";

describe("bitmapScale", () => {
  it("uses the device pixels while the page is under the cap", () => {
    const pageWidth = 612;
    const pageHeight = 792;
    const cssWidth = 816;
    expect(bitmapScale(pageWidth, pageHeight, cssWidth, 2)).toBeCloseTo((cssWidth / pageWidth) * 2);
  });

  it("reduces a deep zoom so the bitmap stays within the cap", () => {
    const pageWidth = 612;
    const pageHeight = 792;
    const cssWidth = 816 * 6;
    const scale = bitmapScale(pageWidth, pageHeight, cssWidth, 2);
    const pixels = pageWidth * scale * (pageHeight * scale);
    expect(pixels).toBeLessThanOrEqual(16000000 + 1);
    expect(scale).toBeLessThan((cssWidth / pageWidth) * 2);
  });
});
