import { describe, expect, it } from "vitest";
import { ApiError } from "../api/client";
import { artifactError, documentError, problemNotices } from "./messages";

describe("documentError", () => {
  it("says the stored PDF cannot be read for a 500", () => {
    expect(documentError(new ApiError(500, "artifact_invalid", "x"), false)).toBe(
      "The stored PDF of this job cannot be read.",
    );
  });

  it("uses the API's message for another error", () => {
    expect(documentError(new ApiError(503, "storage_unavailable", "Storage is down"), false)).toBe(
      "Storage is down",
    );
  });

  it("says the connection failed for a network error", () => {
    expect(documentError(new TypeError("Failed to fetch"), false)).toBe(
      "The PDF could not be loaded. Check the connection and reopen the observation.",
    );
  });
});

describe("artifactError", () => {
  it("says what is missing for a 409", () => {
    expect(artifactError(new ApiError(409, "artifact_not_available", "x"), "parser")).toBe(
      "This job has no parsed text yet. It is stored once the PDF is parsed.",
    );
  });

  it("says the job does not exist for a 404", () => {
    expect(artifactError(new ApiError(404, "job_not_found", "x"), "extraction")).toBe(
      "This job does not exist.",
    );
  });

  it("uses the API's message for another error", () => {
    expect(
      artifactError(new ApiError(503, "storage_unavailable", "Storage is down"), "parser"),
    ).toBe("Storage is down");
  });

  it("says the connection failed for a network error", () => {
    expect(artifactError(new TypeError("Failed to fetch"), "parser")).toBe(
      "The parsed text could not be loaded. Check the connection and reopen the observation.",
    );
  });
});

describe("problemNotices", () => {
  it("joins Advent details under one notice", () => {
    expect(
      problemNotices([
        { code: "advent_symbols_replaced", count: 1 },
        { code: "advent_characters_unverified", count: 2 },
      ]),
    ).toEqual([
      {
        code: "advent",
        text: "This paper uses the 3B2 typesetter. 1 Advent symbol in the parsed text was replaced with the Unicode replacement character because the printed symbol could not be named. 2 Advent characters in the parsed text were left unchanged because the font has not been verified.",
      },
    ]);
  });

  it("omits the typesetter lead when the check failed", () => {
    expect(problemNotices([{ code: "advent_fonts_unchecked", count: 0 }])).toEqual([
      {
        code: "advent",
        text: "The symbol check did not finish, so this paper could not be confirmed free of the rare 3B2 typesetter. If it uses 3B2, a symbol in the parsed text may not be the symbol printed on the page.",
      },
    ]);
  });
});
