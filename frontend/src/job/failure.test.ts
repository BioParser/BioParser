import { describe, expect, it } from "vitest";
import { failureMessage } from "./failure";

describe("failureMessage", () => {
  it("names the stage for a timeout", () => {
    expect(failureMessage("parsing", "timeout")).toBe(
      "The job took too long while the PDF was being parsed.",
    );
  });

  it("uses the file message for an invalid PDF", () => {
    expect(failureMessage("queued", "invalid_pdf")).toBe(
      "The file could not be read as a valid PDF.",
    );
  });

  it("uses the parse message when parsing failed", () => {
    expect(failureMessage("parsing", "parse_failed")).toBe("The PDF could not be parsed.");
  });

  it("uses the extraction message for an extraction failure", () => {
    expect(failureMessage("extracting", "extraction_failed")).toBe(
      "Traits could not be extracted from the parsed document.",
    );
  });
});
