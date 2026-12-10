import { describe, expect, it } from "vitest";
import { piecesOf } from "./CitedText";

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
