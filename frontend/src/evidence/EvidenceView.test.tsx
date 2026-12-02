import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, type Mock, vi } from "vitest";
import { ApiError, type ExtractionArtifact, type ParserArtifact } from "../api/client";
import { artifactError, EvidenceView } from "./EvidenceView";
import type { EvidenceField } from "./fieldEvidence";
import type { Observation } from "./quotation";

// Vitest globals are off, so Testing Library cannot register its cleanup by itself.
afterEach(cleanup);

// jsdom has no layout, so it does not implement scrollIntoView.
const scrollIntoView = vi.fn<Element["scrollIntoView"]>();

// pdf.js needs a real browser. Its pages are tested in PdfPage.test.tsx; here the PDF opens
// and its pages wait for a width that jsdom never reports.
const openPdf = vi.hoisted(() => vi.fn());
vi.mock("../pdf/pdfjs", () => ({ openPdf }));

class NoResizeObserver {
  observe() {}
  disconnect() {}
}

beforeEach(() => {
  stubArtifacts();
  Element.prototype.scrollIntoView = scrollIntoView;
  openPdf.mockResolvedValue({ getPage: vi.fn() });
  vi.stubGlobal("ResizeObserver", NoResizeObserver);
});

afterEach(() => {
  vi.unstubAllGlobals();
  scrollIntoView.mockReset();
  openPdf.mockReset();
  delete (Element.prototype as Partial<Element>).scrollIntoView;
});

function citation(text: string, ...evidence: [string, number, number][]) {
  return {
    kind: "citation" as const,
    text,
    evidence: evidence.map(([block_id, start, end]) => ({ block_id, start, end })),
  };
}

function observation(
  value: ReturnType<typeof citation>,
  unit: ReturnType<typeof citation>,
): Observation {
  return {
    traitCode: { kind: "interpretation", value: "body_mass", passage: value },
    verbatimTraitName: value,
    verbatimScientificName: value,
    verbatimTraitValue: value,
    verbatimTraitUnit: unit,
  };
}

function textBlock(block_id: string, text: string) {
  return {
    block_id,
    order: 0,
    kind: "text" as const,
    role: "body" as const,
    content: { type: "text" as const, text },
  };
}

const PARSER: ParserArtifact = {
  schema_version: "2",
  checksum: "abc",
  parser: { name: "mineru", version: "1", configuration: {} },
  problems: [],
  pages: [
    {
      page_number: 1,
      width: 612,
      height: 792,
      blocks: [textBlock("b0", "Mus musculus weighed 12.5 kg")],
    },
    {
      page_number: 2,
      width: 612,
      height: 792,
      blocks: [textBlock("b3", "The mean was 1"), textBlock("b4", "4 g in adults")],
    },
  ],
};

const EXTRACTION: ExtractionArtifact = {
  schema_version: "2",
  extractor: "default",
  extractor_version: "1",
  observations: [
    observation(citation("12.5", ["b0", 21, 25]), citation("kg", ["b0", 26, 28])),
    observation(citation("14", ["b3", 13, 14], ["b4", 0, 1]), citation("g", ["b4", 2, 3])),
    observation(citation("12.5", ["b9", 0, 4]), citation("kg", ["b9", 5, 7])),
  ],
};

function error(status: number, code: string): Response {
  return Response.json({ detail: { code, message: code } }, { status });
}

// The API for job-1: its two artifacts, the job itself, and its PDF.
function stubArtifacts(
  parser: () => Response = () => Response.json(PARSER),
  extraction: () => Response = () => Response.json(EXTRACTION),
  file: () => Response = () => new Response(new Uint8Array([37, 80, 68, 70])),
): Mock<typeof fetch> {
  const fetchMock = vi.fn<typeof fetch>(async (input) => {
    const path = String(input);
    if (path.endsWith("/parser")) {
      return parser();
    }
    if (path.endsWith("/extraction")) {
      return extraction();
    }
    if (path.endsWith("/file")) {
      return file();
    }
    return Response.json({ job_id: "job-1", status: "done", document_checksum: "abc" });
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

// A results row that opens the view, so focus has somewhere to return to.
function Harness({ index, field = null }: { index: number; field?: EvidenceField | null }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" onClick={() => setOpen(true)}>
        Row
      </button>
      {open && (
        <EvidenceView
          jobId="job-1"
          observationIndex={index}
          field={field}
          onClose={() => setOpen(false)}
        />
      )}
    </>
  );
}

function renderView(index = 0, field: EvidenceField | null = null) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(
    <QueryClientProvider client={queryClient}>
      <Harness index={index} field={field} />
    </QueryClientProvider>,
  );
  const row = screen.getByRole("button", { name: "Row" });
  row.focus();
  fireEvent.click(row);
  return {
    row,
    rerender: (next: number, nextField = field) =>
      view.rerender(
        <QueryClientProvider client={queryClient}>
          <Harness index={next} field={nextField} />
        </QueryClientProvider>,
      ),
  };
}

describe("EvidenceView", () => {
  it("labels a selected citation and updates the same observation's quotation on field change", async () => {
    const { rerender } = renderView(0, "verbatimTraitValue");
    const quote = await screen.findByRole("blockquote");
    expect(quote.querySelector("mark.evidence-field")?.textContent).toBe("12.5");
    expect(screen.getByText("Printed text").nextElementSibling?.textContent).toBe("12.5");
    rerender(0, "verbatimTraitUnit");
    await waitFor(() => expect(quote.querySelector("mark.evidence-field")?.textContent).toBe("kg"));
    expect(screen.getByRole("heading", { level: 2 }).textContent).toContain("Verbatim trait unit");
    expect(document.activeElement).toBe(screen.getByRole("heading", { level: 2 }));
    expect((scrollIntoView.mock.contexts.at(-1) as HTMLElement).textContent).toBe("kg");
  });

  it("distinguishes an interpretation from printed text", async () => {
    const obs = {
      ...EXTRACTION.observations?.[0],
      scientificName: {
        kind: "interpretation",
        value: "Mus musculus",
        passage: citation("Mus musculus", ["b0", 0, 12]),
      },
    };
    stubArtifacts(undefined, () => Response.json({ ...EXTRACTION, observations: [obs] }));
    renderView(0, "scientificName");
    const quote = await screen.findByRole("blockquote");
    expect(quote.querySelector("mark.evidence-passage")?.textContent).toBe("Mus musculus");
    expect(screen.getByText("Interpretation").nextElementSibling?.textContent).toBe("Mus musculus");
    expect(screen.getByText(/The value is an interpretation/)).toBeTruthy();
  });

  it("shows a correction's printed token and the reading of its passage", async () => {
    const obs = {
      ...EXTRACTION.observations?.[0],
      genus: {
        kind: "correction",
        citation: citation("Mus", ["b0", 0, 3]),
        interpretation: {
          kind: "interpretation",
          value: "Mus",
          passage: citation("Mus musculus", ["b0", 0, 12]),
        },
      },
    };
    stubArtifacts(undefined, () => Response.json({ ...EXTRACTION, observations: [obs] }));
    renderView(0, "genus");
    const quote = await screen.findByRole("blockquote");
    expect(quote.querySelector("mark.evidence-field")?.textContent).toBe("Mus");
    expect(quote.querySelector("mark.evidence-passage")?.textContent).toBe(" musculus");
    expect(screen.getByText("Printed text").nextElementSibling?.textContent).toBe("Mus");
    expect(screen.getByText("Source passage").nextElementSibling?.textContent).toBe("Mus musculus");
  });

  it("does not open a PDF for a field without evidence", async () => {
    renderView(0, "sex");
    await screen.findByText("No evidence is available for this field.");
    expect(screen.queryByRole("blockquote")).toBeNull();
    expect(screen.queryByText("In the PDF")).toBeNull();
    expect(openPdf).not.toHaveBeenCalled();
  });

  it("shows the quotation with the value and the unit marked", async () => {
    renderView(0);
    const quote = await screen.findByRole("blockquote");
    expect(quote.textContent).toBe("Mus musculus weighed 12.5 kg");
    const marks = quote.querySelectorAll("mark");
    expect([...marks].map((mark) => [mark.textContent, mark.className])).toEqual([
      ["12.5", "evidence-value"],
      ["kg", "evidence-unit"],
    ]);
    expect(screen.getByText(/page 1/).textContent).toBe("Block b0, page 1");
  });

  it("labels the value and the unit in words, not only by color", async () => {
    renderView(0);
    await screen.findByRole("blockquote");
    expect(screen.getByText("Value").nextElementSibling?.textContent).toBe("12.5");
    expect(screen.getByText("Unit").nextElementSibling?.textContent).toBe("kg");
  });

  it("shows both blocks of a value that continues into a second block", async () => {
    renderView(1);
    await screen.findAllByRole("blockquote");
    const captions = screen.getAllByText(/^Block/).map((caption) => caption.textContent);
    expect(captions).toEqual(["Block b3, page 2", "Block b4, page 2"]);
  });

  it("says when the observation does not exist", async () => {
    renderView(7);
    expect((await screen.findByRole("alert")).textContent).toBe(
      "This job has no observation 8. It has 3.",
    );
  });

  it("says when the extraction results do not match the parsed text", async () => {
    renderView(2);
    expect((await screen.findByRole("alert")).textContent).toContain(
      "The extraction results do not match the parsed text.",
    );
  });

  it("says the extraction results are missing", async () => {
    stubArtifacts(undefined, () => error(409, "artifact_not_available"));
    renderView(0);
    expect((await screen.findByRole("alert")).textContent).toBe(
      "This job has no extraction results yet. They are stored once the job is done.",
    );
  });

  it("keeps the value and the unit when the parsed text cannot be read", async () => {
    stubArtifacts(() => error(500, "artifact_invalid"));
    renderView(0);
    expect((await screen.findByRole("alert")).textContent).toBe(
      "The stored parsed text of this job cannot be read.",
    );
    expect(screen.getByText("Value").nextElementSibling?.textContent).toBe("12.5");
    expect(screen.queryByRole("blockquote")).toBeNull();
  });

  it("moves focus to the view when it opens", async () => {
    renderView(0);
    await waitFor(() =>
      expect(document.activeElement).toBe(screen.getByRole("heading", { level: 2 })),
    );
  });

  it("returns focus to the row on close", async () => {
    const { row } = renderView(0);
    fireEvent.click(await screen.findByRole("button", { name: "Close" }));
    expect(screen.queryByRole("region")).toBeNull();
    expect(document.activeElement).toBe(row);
  });

  it("closes on Escape", async () => {
    const { row } = renderView(0);
    fireEvent.keyDown(await screen.findByRole("heading", { level: 2 }), { key: "Escape" });
    expect(screen.queryByRole("heading", { level: 2 })).toBeNull();
    expect(document.activeElement).toBe(row);
  });

  it("scrolls the value into view", async () => {
    renderView(0);
    await screen.findByRole("blockquote");
    await waitFor(() => expect(scrollIntoView).toHaveBeenCalled());
    const target = scrollIntoView.mock.contexts.at(-1);
    expect(target).toBeInstanceOf(HTMLElement);
    expect((target as HTMLElement).className).toBe("evidence-value");
    expect((target as HTMLElement).closest("blockquote")).not.toBeNull();
  });

  it("scrolls to the value of the next observation", async () => {
    const { rerender } = renderView(0);
    await screen.findByRole("blockquote");
    rerender(1);
    await screen.findAllByText(/page 2/);
    await waitFor(() =>
      expect((scrollIntoView.mock.contexts.at(-1) as HTMLElement).textContent).toBe("1"),
    );
  });

  it("does not scroll when there is no quotation", async () => {
    stubArtifacts(() => error(500, "artifact_invalid"));
    renderView(0);
    await screen.findByRole("alert");
    expect(scrollIntoView).not.toHaveBeenCalled();
  });

  it("reuses the artifacts and the PDF for another observation of the job", async () => {
    const fetchMock = stubArtifacts();
    const { rerender } = renderView(0);
    await screen.findByRole("blockquote");
    await screen.findByText(/^Page 1/);
    rerender(1);
    await screen.findAllByText(/page 2/);
    await screen.findByText(/^Page 2/);
    expect(fetchMock.mock.calls.map(([input]) => String(input)).sort()).toEqual([
      "/api/documents/abc/file",
      "/api/jobs/job-1/artifacts/extraction",
      "/api/jobs/job-1/artifacts/parser",
      "/api/jobs/job-1?detail=full",
    ]);
    expect(openPdf).toHaveBeenCalledTimes(1);
  });

  it("shows the page of the block under the quotation", async () => {
    renderView(0);
    await screen.findByRole("blockquote");
    expect(await screen.findByRole("img", { name: "Page 1 of the PDF" })).toBeDefined();
  });

  it("does not warn when every symbol was matched", async () => {
    renderView(0);
    await screen.findByRole("blockquote");
    expect(screen.queryByText(/3B2 typesetter/)).toBeNull();
  });

  it("warns when the parser replaced symbols it could not match", async () => {
    stubArtifacts(() =>
      Response.json({
        ...PARSER,
        problems: [{ code: "advent_symbols_replaced", count: 2 }],
      }),
    );
    renderView(0);
    expect((await screen.findByText(/3B2 typesetter/)).textContent).toBe(
      "This paper uses the 3B2 typesetter. 2 Advent symbols in the parsed text were replaced with the Unicode replacement character because the printed symbols could not be named.",
    );
  });

  it("warns when the symbol repair did not run", async () => {
    stubArtifacts(() =>
      Response.json({
        ...PARSER,
        problems: [{ code: "advent_fonts_unchecked", count: 0 }],
      }),
    );
    renderView(0);
    expect((await screen.findByText(/symbol check did not finish/)).textContent).toBe(
      "The symbol check did not finish, so this paper could not be confirmed free of the rare 3B2 typesetter. If it uses 3B2, a symbol in the parsed text may not be the symbol printed on the page.",
    );
  });

  it("warns when an unseen Advent face was left as the font claims", async () => {
    stubArtifacts(() =>
      Response.json({
        ...PARSER,
        problems: [{ code: "advent_characters_unverified", count: 58 }],
      }),
    );
    renderView(0);
    expect((await screen.findByText(/3B2 typesetter/)).textContent).toBe(
      "This paper uses the 3B2 typesetter. 58 Advent characters in the parsed text were left unchanged because the font has not been verified.",
    );
  });

  it("warns when a page of Advent fonts could not be counted", async () => {
    stubArtifacts(() =>
      Response.json({
        ...PARSER,
        problems: [{ code: "advent_pages_uncounted", count: 1 }],
      }),
    );
    renderView(0);
    expect((await screen.findByText(/3B2 typesetter/)).textContent).toBe(
      "This paper uses the 3B2 typesetter. On 1 page, the drawing commands could not be counted, so an Advent symbol in the parsed text may have been replaced with the Unicode replacement character without that replacement being reported.",
    );
  });

  it("names a single unmatched symbol", async () => {
    stubArtifacts(() =>
      Response.json({
        ...PARSER,
        problems: [{ code: "advent_symbols_replaced", count: 1 }],
      }),
    );
    renderView(0);
    expect((await screen.findByText(/3B2 typesetter/)).textContent).toBe(
      "This paper uses the 3B2 typesetter. 1 Advent symbol in the parsed text was replaced with the Unicode replacement character because the printed symbol could not be named.",
    );
  });

  it("puts every Advent problem in one notice", async () => {
    stubArtifacts(() =>
      Response.json({
        ...PARSER,
        problems: [
          { code: "advent_symbols_replaced", count: 2 },
          { code: "advent_characters_unverified", count: 58 },
          { code: "advent_pages_uncounted", count: 1 },
        ],
      }),
    );
    renderView(0);
    expect((await screen.findByText(/3B2 typesetter/)).textContent).toBe(
      "This paper uses the 3B2 typesetter. 2 Advent symbols in the parsed text were replaced with the Unicode replacement character because the printed symbols could not be named. 58 Advent characters in the parsed text were left unchanged because the font has not been verified. On 1 page, the drawing commands could not be counted, so an Advent symbol in the parsed text may have been replaced with the Unicode replacement character without that replacement being reported.",
    );
  });

  it("keeps the quotation when the PDF is missing", async () => {
    stubArtifacts(undefined, undefined, () => error(404, "document_not_found"));
    renderView(0);
    expect((await screen.findByRole("alert")).textContent).toBe("The PDF of this job is missing.");
    expect(screen.getByRole("blockquote").textContent).toBe("Mus musculus weighed 12.5 kg");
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
