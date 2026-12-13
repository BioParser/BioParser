import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, describe, expect, it, type Mock, vi } from "vitest";
import type { EtsRow, ExtractionArtifact, Observation } from "../api/client";
import { saveFile } from "../results/saveFile";
import { JobDetailPage } from "./JobDetailPage";

// The browser download is replaced, so a test reads the file the page built.
vi.mock("../results/saveFile", () => ({ saveFile: vi.fn() }));

const JOB_ID = "b3f1c2a4-8d7e-4a65-9e31-123456789abc";
const job = {
  job_id: JOB_ID,
  status: "done",
  display_name: "study.pdf",
  parser: "mineru",
  extractor: "default",
  created_at: "2026-11-10T10:00:00Z",
  document_checksum: "a".repeat(64),
};

function etsRow(overrides: Partial<EtsRow> = {}): EtsRow {
  return {
    verbatimTraitName: "body mass",
    scientificName: "Mus musculus",
    verbatimScientificName: "M. musculus",
    verbatimTraitValue: "21.5",
    verbatimTraitUnit: "g",
    measurementID: "1",
    warnings: "",
    references: "a".repeat(64),
    ...overrides,
  };
}

let fetchMock: Mock<typeof fetch>;

function citedObservation(): Observation {
  return {
    verbatimTraitName: {
      kind: "citation",
      text: "body mass",
      evidence: [{ block_id: "b1", start: 0, end: 4 }],
    },
    verbatimTraitValue: {
      kind: "citation",
      text: "21.5",
      evidence: [{ block_id: "b1", start: 5, end: 9 }],
    },
  };
}

function extractionArtifact(observations: Observation[]): ExtractionArtifact {
  return {
    schema_version: "2",
    extractor: job.extractor,
    extractor_version: "test",
    observations,
  };
}

// The job read, the results, and artifacts when the inspector is open.
function stubApi(ets: () => Response, extraction?: ExtractionArtifact) {
  fetchMock = vi.fn<typeof fetch>(async (input) => {
    const path = String(input);
    if (path.endsWith("/ets")) return ets();
    if (path.includes("/artifacts/extraction") && extraction !== undefined) {
      return Response.json(extraction);
    }
    if (path.includes("/artifacts/")) {
      return Response.json(
        { detail: { code: "artifact_not_available", message: "x" } },
        { status: 409 },
      );
    }
    return Response.json(job);
  });
  vi.stubGlobal("fetch", fetchMock);
}

function stubRows(rows: EtsRow[], extraction?: ExtractionArtifact) {
  stubApi(
    () => Response.json({ rows, author: "BioParser", bibliographicCitation: null }),
    extraction,
  );
}

function stubMatchMedia(matches = true) {
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches,
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  }));
}

function stubResizeObserver() {
  class ResizeObserverStub {
    observe = vi.fn();
    unobserve = vi.fn();
    disconnect = vi.fn();
  }
  window.ResizeObserver = ResizeObserverStub as unknown as typeof ResizeObserver;
}

function renderPage(path = `/jobs/${JOB_ID}`) {
  stubMatchMedia();
  stubResizeObserver();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const router = createMemoryRouter([{ path: "/jobs/:jobId", element: <JobDetailPage /> }], {
    initialEntries: [path],
  });
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return { router, client };
}

async function bodyRows(): Promise<HTMLElement[]> {
  const table = await screen.findByRole("table");
  return within(table).getAllByRole("row").slice(1);
}

// The field list under an expanded row: [label, value text] for each field.
function fieldList(observationNumber: number): HTMLElement | null {
  return document.querySelector(`dl[aria-label="Fields of observation ${observationNumber}"]`);
}

function listedFields(observationNumber = 1): [string, string][] {
  const list = fieldList(observationNumber);
  if (list === null) throw new Error(`observation ${observationNumber} is not expanded`);
  return [...list.querySelectorAll(".results-field")].map((field) => [
    field.querySelector("dt")?.textContent ?? "",
    field.querySelector("dd")?.textContent ?? "",
  ]);
}

async function savedText(call: number): Promise<{ name: string; type: string; text: string }> {
  const [name, blob] = vi.mocked(saveFile).mock.calls[call];
  const bytes = new Uint8Array(await blob.arrayBuffer());
  // fatal: invalid UTF-8 throws instead of turning into replacement characters.
  return { name, type: blob.type, text: new TextDecoder("utf-8", { fatal: true }).decode(bytes) };
}

function downloadCsv() {
  fireEvent.click(screen.getByRole("button", { name: "Download" }));
  fireEvent.click(screen.getByRole("menuitem", { name: "CSV" }));
}

function downloadJson() {
  fireEvent.click(screen.getByRole("button", { name: "Download" }));
  fireEvent.click(screen.getByRole("menuitem", { name: "JSON" }));
}

afterEach(() => {
  cleanup();
  vi.mocked(saveFile).mockClear();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("JobDetailPage results", () => {
  it("shows dataset metadata above the observation table", async () => {
    const citation = "Doe, J. (2024)";
    stubApi(() =>
      Response.json({
        rows: [etsRow()],
        author: "BioParser",
        bibliographicCitation: citation,
      }),
    );
    renderPage();
    await screen.findByRole("table");
    expect(screen.getByRole("heading", { name: "Extracted Data" })).toBeDefined();
    const region = screen.getByRole("region", { name: "Dataset metadata" });
    expect(within(region).getByText(citation)).toBeDefined();
    expect(within(region).getByText("BioParser")).toBeDefined();
  });

  it("shows one row per ETS row with taxon, trait, reported value and flag", async () => {
    stubRows([
      etsRow(),
      etsRow({ measurementID: "2", scientificName: null, verbatimScientificName: "Sorex sp." }),
    ]);
    renderPage();
    const rows = await bodyRows();
    expect(rows).toHaveLength(2);
    const first = rows[0];
    expect(
      within(first).getByRole("button", { name: "Show fields of observation 1" }),
    ).toBeDefined();
    expect(within(first).getAllByRole("cell")[1].textContent).toBe("1");
    expect(within(first).getByText("Mus musculus")).toBeDefined();
    expect(within(first).getByText("body mass")).toBeDefined();
    expect(within(first).getByText("21.5 g")).toBeDefined();
    expect(within(first).getByText("None")).toBeDefined();
    // No scientificName: the printed name is shown.
    expect(within(rows[1]).getByText("Sorex sp.")).toBeDefined();
    expect(fetchMock).toHaveBeenCalledWith(`/api/jobs/${JOB_ID}/ets`, expect.anything());
  });

  it("shows a row that has no printed name", async () => {
    stubRows([etsRow({ scientificName: null, verbatimScientificName: null })]);
    renderPage();
    const [row] = await bodyRows();
    expect(within(row).getByText("Not reported")).toBeDefined();
    expect(within(row).getByText("body mass")).toBeDefined();
    expect(within(row).getByText("21.5 g")).toBeDefined();
  });

  it("prefers traitName in the Trait column while keeping the printed reported value", async () => {
    stubRows([
      etsRow({ traitID: "T1", traitName: "Body mass", traitValue: "0.0215", traitUnit: "kg" }),
      etsRow({ measurementID: "2", traitName: null, verbatimTraitName: "FA" }),
    ]);
    renderPage();
    const [first, second] = await bodyRows();
    expect(within(first).getByText("Body mass")).toBeDefined();
    expect(within(first).getByText("21.5 g")).toBeDefined();
    expect(within(first).queryByText("body mass")).toBeNull();
    expect(within(first).queryByText("0.0215 kg")).toBeNull();
    expect(within(second).getByText("FA")).toBeDefined();
    expect(screen.getByRole("columnheader", { name: "Trait" })).toBeDefined();
    expect(screen.queryByRole("columnheader", { name: "Normalized value" })).toBeNull();
  });

  it("flags a row with one warning, as text, and explains it in the field list", async () => {
    stubRows([etsRow({ warnings: "not_numeric:age" })]);
    renderPage();
    const [row] = await bodyRows();
    const flag = within(row).getAllByRole("cell")[5];
    expect(flag.textContent).toBe("1 warning");
    // Not a disclosure: the field list explains each warning.
    expect(flag.querySelector("details, summary, button")).toBeNull();
    expect(screen.getByText("1 row of 1 flagged.")).toBeDefined();

    fireEvent.click(within(row).getByRole("button", { name: "Show fields of observation 1" }));
    expect(new Map(listedFields()).get("Age")).toBe(
      "EmptyThe age is not a number. The printed text is kept.",
    );
  });

  it("lists an unverified name without flagging the row", async () => {
    stubRows([
      etsRow({ warnings: "not_verified:scientificName" }),
      etsRow({ measurementID: "2", warnings: "not_numeric:age" }),
    ]);
    renderPage();
    const [row] = await bodyRows();
    expect(within(row).getAllByRole("cell")[5].textContent).toBe("1 notice");
    expect(within(row).queryByText("⚑", { exact: false })).toBeNull();
    expect(screen.getByText("1 row of 2 flagged.")).toBeDefined();

    fireEvent.click(screen.getByRole("checkbox", { name: "Hide rows with warnings" }));
    const visible = await bodyRows();
    expect(visible).toHaveLength(1);
    expect(within(visible[0]).getAllByRole("cell")[1].textContent).toBe("1");
  });

  it("flags a row for a code the UI does not know", async () => {
    stubRows([etsRow({ warnings: "not_verified:scientificName | new_kind:age" })]);
    renderPage();
    const [row] = await bodyRows();
    expect(within(row).getByText("2 warnings")).toBeDefined();
    expect(screen.getByText("1 row of 1 flagged.")).toBeDefined();
  });

  it("lists the codes that name no field after the fields", async () => {
    stubRows([
      etsRow({
        warnings: "not_numeric:age | no_colon | new_kind:notAColumn | no_colon",
      }),
    ]);
    renderPage();
    const [row] = await bodyRows();
    expect(within(row).getByText("4 warnings")).toBeDefined();
    fireEvent.click(within(row).getByRole("button", { name: "Show fields of observation 1" }));
    const fields = listedFields();
    // Each code once, after the last field.
    expect(fields.at(-1)).toEqual(["Other warnings", "no_colonnew_kind:notAColumn"]);
    expect(fields.filter(([label]) => label === "Other warnings")).toHaveLength(1);
  });

  it("has no other warnings item when every code names a field", async () => {
    stubRows([etsRow({ warnings: "not_numeric:age" })]);
    renderPage();
    const [row] = await bodyRows();
    fireEvent.click(within(row).getByRole("button", { name: "Show fields of observation 1" }));
    expect(listedFields().map(([label]) => label)).not.toContain("Other warnings");
  });

  it("hides flagged rows, says how many, and still downloads every row", async () => {
    stubRows([
      etsRow({ warnings: "not_numeric:age" }),
      etsRow({ measurementID: "2" }),
      etsRow({ measurementID: "3", warnings: "out_of_range:month" }),
    ]);
    renderPage();
    expect(await bodyRows()).toHaveLength(3);
    expect(screen.getByText("2 rows of 3 flagged.")).toBeDefined();

    fireEvent.click(screen.getByRole("checkbox", { name: "Hide rows with warnings" }));
    const visible = await bodyRows();
    expect(visible).toHaveLength(1);
    expect(within(visible[0]).getAllByRole("cell")[1].textContent).toBe("2");
    expect(screen.getByText("2 rows hidden. Showing 1 of 3.").getAttribute("role")).toBe("status");

    downloadCsv();
    const { text } = await savedText(0);
    expect(text.split("\r\n").filter((line) => line !== "")).toHaveLength(4);
  });

  it("says when every row is hidden", async () => {
    stubRows([etsRow({ warnings: "not_numeric:age" })]);
    renderPage();
    await bodyRows();
    fireEvent.click(screen.getByRole("checkbox", { name: "Hide rows with warnings" }));
    expect(screen.queryByRole("table")).toBeNull();
    expect(screen.getByText(/Every observation has a warning/)).toBeDefined();
  });

  it("says that no observations were found", async () => {
    stubRows([]);
    renderPage();
    expect(await screen.findByText("No observations were found in this document.")).toBeDefined();
    expect(screen.queryByRole("table")).toBeNull();
    expect(screen.queryByRole("checkbox")).toBeNull();
  });

  it("with inspector closed, row and flag clicks toggle fields and leave search empty", async () => {
    stubRows([etsRow({ warnings: "not_numeric:age" }), etsRow({ measurementID: "2" })]);
    const { router } = renderPage();
    const [flagged, clean] = await bodyRows();
    expect(router.state.location.search).toBe("");

    fireEvent.click(within(clean).getByText("Mus musculus"));
    expect(router.state.location.search).toBe("");
    expect(fieldList(2)).not.toBeNull();

    fireEvent.click(within(clean).getByText("Mus musculus"));
    expect(router.state.location.search).toBe("");
    expect(fieldList(2)).toBeNull();

    fireEvent.click(within(flagged).getByText("1 warning"));
    expect(router.state.location.search).toBe("");
    expect(fieldList(1)).not.toBeNull();
  });

  it("with inspector open, row click selects and a second click keeps the selection", async () => {
    stubRows([etsRow(), etsRow({ measurementID: "2", warnings: "not_numeric:age" })]);
    const { router } = renderPage(`/jobs/${JOB_ID}?inspect=1&pane=parse`);
    const rows = await bodyRows();

    fireEvent.click(within(rows[1]).getByText("body mass"));
    expect(router.state.location.search).toBe("?inspect=1&pane=parse&observation=1");
    const selected = (await bodyRows())[1];
    expect(selected.getAttribute("aria-current")).toBe("true");
    expect(fieldList(2)).not.toBeNull();

    fireEvent.click(within(rows[1]).getByText("body mass"));
    expect(router.state.location.search).toBe("?inspect=1&pane=parse&observation=1");
    const after = (await bodyRows())[1];
    expect(after.getAttribute("aria-current")).toBe("true");
    expect(fieldList(2)).toBeNull();
  });

  it("keeps the tab and the PDF page when selecting another row", async () => {
    stubRows([etsRow(), etsRow({ measurementID: "2" })]);
    const { router } = renderPage(`/jobs/${JOB_ID}?inspect=1&pane=parse&observation=0&page=8`);
    // observation=0 is expanded, so the second observation is the third body row.
    const second = (await bodyRows())[2];

    fireEvent.click(within(second).getByText("Mus musculus"));
    expect(router.state.location.search).toBe("?inspect=1&pane=parse&observation=1&page=8");
  });

  it("keeps the evidence tab and the PDF page when selecting another row", async () => {
    stubRows([etsRow(), etsRow({ measurementID: "2" })]);
    const { router } = renderPage(`/jobs/${JOB_ID}?inspect=1&pane=evidence&observation=0&page=8`);
    const second = (await bodyRows())[2];

    fireEvent.click(within(second).getByText("Mus musculus"));
    expect(router.state.location.search).toBe("?inspect=1&pane=evidence&observation=1&page=8");
  });

  it("switches to the evidence tab when a field is clicked", async () => {
    stubRows([etsRow()], extractionArtifact([citedObservation()]));
    const { router } = renderPage(`/jobs/${JOB_ID}?inspect=1&pane=parse&observation=0&page=8`);
    await bodyRows();
    const fields = fieldList(1);
    expect(fields).not.toBeNull();

    const field = await within(fields as HTMLElement).findByRole("button", {
      name: /Verbatim trait value/,
    });
    fireEvent.click(field);
    expect(router.state.location.search).toBe("?inspect=1&pane=evidence&observation=0&page=8");
  });

  it("expands fields via the chevron without selecting when the inspector is closed", async () => {
    stubRows([etsRow(), etsRow({ measurementID: "2" })]);
    const { router } = renderPage();
    const [first] = await bodyRows();
    const toggle = within(first).getByRole("button", { name: "Show fields of observation 1" });
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(fieldList(1)).toBeNull();

    fireEvent.click(toggle);
    expect(router.state.location.search).toBe("");
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    expect(fieldList(1)).not.toBeNull();
    // Field labels are not links until the inspector is open.
    expect(within(fieldList(1) as HTMLElement).queryByRole("button")).toBeNull();
  });

  it("lists a row's filled fields in ETS column order when it is expanded", async () => {
    stubRows([
      etsRow({
        traitID: "T1",
        lifeStage: "adult",
        sex: "",
        individualCount: "   ",
        aggregateMeasure: "FALSE",
        measurementRemarks: "line 1\nline 2",
        verbatimLocality: "Åland",
        warnings: "not_numeric:age",
      }),
    ]);
    renderPage();
    const [row] = await bodyRows();
    const toggle = within(row).getByRole("button", { name: "Show fields of observation 1" });
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(fieldList(1)).toBeNull();

    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    const rows = await bodyRows();
    expect(rows).toHaveLength(2);
    expect(toggle.getAttribute("aria-controls")).toBe(rows[1].id);
    expect(listedFields()).toEqual([
      ["Trait ID", "T1"],
      ["Verbatim trait name", "body mass"],
      ["Scientific name", "Mus musculus"],
      ["Verbatim scientific name", "M. musculus"],
      ["Verbatim trait value", "21.5"],
      ["Verbatim trait unit", "g"],
      ["Life stage", "adult"],
      // age is empty, but its warning gives it a place.
      ["Age", "EmptyThe age is not a number. The printed text is kept."],
      ["Measurement remarks", "line 1\nline 2"],
      ["Aggregate measure", "No"],
      ["Measurement ID", "1"],
      ["References", "a".repeat(64)],
      ["Verbatim locality", "Åland"],
    ]);
    // Empty and blank columns, and the warnings column itself, are not listed.
    expect(within(rows[1]).queryByText("Sex")).toBeNull();
    expect(within(rows[1]).queryByText("Individual count")).toBeNull();
    expect(within(rows[1]).queryByText("Warnings")).toBeNull();

    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(await bodyRows()).toHaveLength(1);
  });

  it("marks each field that a warning names next to its value", async () => {
    stubRows([
      etsRow({
        age: "about 3",
        year: "2001",
        month: "13",
        day: "40",
        warnings:
          "not_verified:scientificName | not_numeric:age | not_a_date:year,month,day | " +
          "not_in_vocabulary:basisOfRecord | new_kind:habitat",
      }),
    ]);
    renderPage();
    const [row] = await bodyRows();
    fireEvent.click(within(row).getByRole("button", { name: "Show fields of observation 1" }));
    const fields = new Map(listedFields());
    // An informational code is explained with the info mark, in grey. A known code shows only its
    // explanation: the code itself is in the CSV.
    expect(fields.get("Scientific name")).toBe(
      "Mus musculusThe scientific name is the model's reading. No taxonomy lookup has confirmed it.",
    );
    expect(fields.get("Age")).toBe("about 3The age is not a number. The printed text is kept.");
    // One code that names three columns marks each of them.
    for (const label of ["Year", "Month", "Day"]) {
      expect(fields.get(label)).toContain(
        "The year, month, and day together are not a calendar day.",
      );
    }
    // The column is empty but the warning still lists it so the curator sees the notice.
    expect(fields.get("Basis of record")).toBe(
      "EmptyThe basis of record is not one of the accepted values. The column is left empty.",
    );
    // A kind the UI does not know is shown as its code.
    expect(fields.get("Habitat")).toBe("Emptynew_kind:habitat");
    // The flag sign is not read out: the text says what is wrong.
    const mark = within(fieldList(1) as HTMLElement).getByText("new_kind:habitat").parentElement;
    expect(mark?.querySelector("svg.results-mark")).not.toBeNull();
  });

  it("with inspector open, selecting another row keeps an already-expanded row open", async () => {
    stubRows([etsRow(), etsRow({ measurementID: "2" })]);
    const { router } = renderPage(`/jobs/${JOB_ID}?inspect=1&pane=parse`);
    const [first] = await bodyRows();
    fireEvent.click(within(first).getByRole("button", { name: "Show fields of observation 1" }));
    expect(fieldList(1)).not.toBeNull();
    expect(router.state.location.search).toBe("?inspect=1&pane=parse");

    const second = (await bodyRows())[2];
    fireEvent.click(within(second).getByText("Mus musculus"));
    expect(router.state.location.search).toBe("?inspect=1&pane=parse&observation=1");
    const rows = await bodyRows();
    expect(rows).toHaveLength(4);
    expect(rows[2].getAttribute("aria-current")).toBe("true");
    expect(fieldList(1)).not.toBeNull();
    expect(fieldList(2)).not.toBeNull();
  });

  it("keeps a row expanded when flagged rows are hidden and shown again", async () => {
    stubRows([etsRow({ warnings: "not_numeric:age" }), etsRow({ measurementID: "2" })]);
    renderPage();
    const [flagged] = await bodyRows();
    fireEvent.click(within(flagged).getByRole("button", { name: "Show fields of observation 1" }));
    const hide = screen.getByRole("checkbox", { name: "Hide rows with warnings" });
    fireEvent.click(hide);
    expect(await bodyRows()).toHaveLength(1);
    fireEvent.click(hide);
    const rows = await bodyRows();
    expect(rows).toHaveLength(3);
    expect(rows[1].classList.contains("results-fields-row")).toBe(true);
  });

  it("resets the expanded rows and hide-flagged when the page moves to another job", async () => {
    const OTHER_ID = "c4e2d3b5-9e8f-4b76-8f42-23456789abcd";
    fetchMock = vi.fn<typeof fetch>(async (input) => {
      const path = String(input);
      if (path.endsWith("/ets")) {
        return Response.json({
          rows: [etsRow({ warnings: "not_numeric:age" }), etsRow({ measurementID: "2" })],
        });
      }
      return Response.json({ ...job, job_id: path.includes(OTHER_ID) ? OTHER_ID : JOB_ID });
    });
    vi.stubGlobal("fetch", fetchMock);
    const { router } = renderPage();
    await bodyRows();
    await act(async () => {
      await router.navigate(`/jobs/${OTHER_ID}`);
    });
    const [, second] = await bodyRows();
    fireEvent.click(within(second).getByRole("button", { name: "Show fields of observation 2" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Hide rows with warnings" }));
    expect(fieldList(2)).not.toBeNull();

    // Back to the first job, whose record is cached, so the page shows it at once and the
    // results stay mounted unless they are keyed by job.
    await act(async () => {
      await router.navigate(-1);
    });
    expect(screen.getByText(JOB_ID)).toBeDefined();
    expect(await bodyRows()).toHaveLength(2);
    expect(fieldList(2)).toBeNull();
    expect(
      (screen.getByRole("checkbox", { name: "Hide rows with warnings" }) as HTMLInputElement)
        .checked,
    ).toBe(false);
  });

  it("downloads the CSV in API column order, UTF-8, with RFC 4180 quoting", async () => {
    stubRows([
      etsRow({
        verbatimScientificName: 'Sorex "araneus", juv.',
        measurementRemarks: "line 1\nline 2",
        verbatimLocality: "Åland",
        warnings: "not_a_date:year,month,day | not_numeric:age",
        aggregateMeasure: "TRUE",
      }),
    ]);
    renderPage();
    await bodyRows();
    downloadCsv();
    const { name, type, text } = await savedText(0);
    expect(name).toBe(`study-${JOB_ID}.csv`);
    expect(type).toBe("text/csv;charset=utf-8");
    const header = text.slice(0, text.indexOf("\r\n")).split(",");
    expect(header.slice(0, 5)).toEqual([
      "traitID",
      "traitName",
      "verbatimTraitName",
      "scientificName",
      "verbatimScientificName",
    ]);
    expect(text).toContain('"Sorex ""araneus"", juv."');
    expect(text).toContain('"line 1\nline 2"');
    expect(text).toContain("Åland");
    expect(text).toContain('"not_a_date:year,month,day | not_numeric:age"');
    expect(text).toContain(",TRUE,");
    expect(text.endsWith("\r\n")).toBe(true);
  });

  it("downloads the JSON body as returned", async () => {
    const rows = [etsRow({ warnings: "not_numeric:age" }), etsRow({ measurementID: "2" })];
    stubRows(rows);
    renderPage();
    await bodyRows();
    downloadJson();
    const { name, type, text } = await savedText(0);
    expect(name).toBe(`study-${JOB_ID}.json`);
    expect(type).toBe("application/json");
    expect(JSON.parse(text)).toEqual({
      rows,
      author: "BioParser",
      bibliographicCitation: null,
    });
  });

  it("says the results cannot be read on artifact_invalid, and offers no downloads", async () => {
    stubApi(() =>
      Response.json(
        { detail: { code: "artifact_invalid", message: "Job artifact is missing or invalid" } },
        { status: 500 },
      ),
    );
    renderPage();
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("The results of this job cannot be read.");
    expect((screen.getByRole("button", { name: "Download" }) as HTMLButtonElement).disabled).toBe(
      true,
    );
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    // artifact_invalid is final: one request, no retries.
    expect(fetchMock.mock.calls.filter(([url]) => String(url).endsWith("/ets"))).toHaveLength(1);
  });

  it("retries a 503, then offers to try again, and recovers", async () => {
    vi.useFakeTimers();
    let available = false;
    stubApi(() =>
      available
        ? Response.json({ rows: [etsRow()] })
        : Response.json(
            { detail: { code: "storage_unavailable", message: "Artifact storage unavailable" } },
            { status: 503 },
          ),
    );
    renderPage();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1500);
    });
    expect(screen.getByText("The results are temporarily unavailable. Retrying…")).toBeDefined();
    // React Query waits 1 s, 2 s, then 4 s between its three retries.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(8000);
    });
    expect(screen.getByRole("alert").textContent).toContain(
      "The results are temporarily unavailable. Try again in a moment.",
    );
    expect((screen.getByRole("button", { name: "Download" }) as HTMLButtonElement).disabled).toBe(
      true,
    );

    available = true;
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10);
    });
    expect(screen.getByRole("table")).toBeDefined();
  });
});
