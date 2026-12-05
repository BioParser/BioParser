import { ApiError, type ParseProblem } from "../api/client";

// Shared error and notice text for the inspector.

export function documentError(error: Error, fromJob: boolean): string {
  if (error instanceof TypeError) {
    return "The PDF could not be loaded. Check the connection and reopen the observation.";
  }
  if (!(error instanceof ApiError)) {
    // pdf.js could not open the bytes the API sent.
    return "The PDF of this job cannot be opened. The file may be damaged.";
  }
  if (fromJob) {
    return error.status === 404 ? "This job does not exist." : error.message;
  }
  switch (error.status) {
    case 404:
      return "The PDF of this job is missing.";
    case 500:
      return "The stored PDF of this job cannot be read.";
    default:
      return error.message;
  }
}

export function artifactError(error: Error, kind: "parser" | "extraction"): string {
  const name = kind === "parser" ? "parsed text" : "extraction results";
  if (!(error instanceof ApiError)) {
    return `The ${name} could not be loaded. Check the connection and reopen the observation.`;
  }
  switch (error.status) {
    case 404:
      return "This job does not exist.";
    case 409:
      return kind === "parser"
        ? "This job has no parsed text yet. It is stored once the PDF is parsed."
        : "This job has no extraction results yet. They are stored once the job is done.";
    case 500:
      return `The stored ${name} of this job cannot be read.`;
    default:
      return error.message;
  }
}

// Advent problems share one notice. The lead names the typesetter, then one sentence each.
// A failed check does not know the typesetter, so that notice has no lead.
// An unknown code has no sentence yet.
export function problemNotices(problems: ParseProblem[]): { code: string; text: string }[] {
  const details: string[] = [];
  for (const problem of problems) {
    const text = problemText(problem);
    if (text !== null) {
      details.push(text);
    }
  }
  if (details.length === 0) {
    return [];
  }
  const failed = problems.every((problem) => problem.code === "advent_fonts_unchecked");
  const text = failed
    ? details.join(" ")
    : `This paper uses the 3B2 typesetter. ${details.join(" ")}`;
  return [{ code: "advent", text }];
}

function problemText(problem: ParseProblem): string | null {
  if (problem.code === "advent_fonts_unchecked") {
    return "The symbol check did not finish, so this paper could not be confirmed free of the rare 3B2 typesetter. If it uses 3B2, a symbol in the parsed text may not be the symbol printed on the page.";
  }
  if (problem.code === "advent_symbols_replaced" && problem.count >= 1) {
    if (problem.count === 1) {
      return "1 Advent symbol in the parsed text was replaced with the Unicode replacement character because the printed symbol could not be named.";
    }
    return `${problem.count} Advent symbols in the parsed text were replaced with the Unicode replacement character because the printed symbols could not be named.`;
  }
  if (problem.code === "advent_characters_unverified" && problem.count >= 1) {
    if (problem.count === 1) {
      return "1 Advent character in the parsed text was left unchanged because the font has not been verified.";
    }
    return `${problem.count} Advent characters in the parsed text were left unchanged because the font has not been verified.`;
  }
  if (problem.code === "advent_pages_uncounted" && problem.count >= 1) {
    if (problem.count === 1) {
      return "On 1 page, the drawing commands could not be counted, so an Advent symbol in the parsed text may have been replaced with the Unicode replacement character without that replacement being reported.";
    }
    return `On ${problem.count} pages, the drawing commands could not be counted, so an Advent symbol in the parsed text may have been replaced with the Unicode replacement character without that replacement being reported.`;
  }
  return null;
}
