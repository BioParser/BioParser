import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, describe, expect, it, type Mock, vi } from "vitest";
import { clearApiKey, setApiKey } from "../api/apiKey";
import type { EtsRow, EtsRowsResponse, UpdateEtsRowsRequest } from "../api/client";
import { applyRowEdits } from "../results/fields";
import { AUTOSAVE_DEBOUNCE_MS, chunkRowPatches, MAX_EDITS_PER_PATCH } from "../results/JobResults";
import { saveFile } from "../results/saveFile";
import { resultsQueryKey } from "../results/useJobResults";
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
  parsing_started_at: null,
  parsed_at: null,
  extracting_started_at: null,
  finished_at: null,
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

// The job read, the results, and the evidence artifacts (409 is enough to open the view).
function stubApi(
  ets: () => Response,
  patchEts?: (body: UpdateEtsRowsRequest) => Response | Promise<Response>,
) {
  fetchMock = vi.fn<typeof fetch>(async (input, init) => {
    const path = String(input);
    if (path.endsWith("/ets") && init?.method === "PATCH") {
      if (patchEts) {
        return patchEts(JSON.parse(String(init.body)) as UpdateEtsRowsRequest);
      }
      return ets();
    }
    if (path.endsWith("/ets")) return ets();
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

const DATASET_CITATION = "a".repeat(64);
const DATASET_AUTHOR = "BioParser";

function stubRows(
  rows: EtsRow[],
  options?: {
    patch?: (body: UpdateEtsRowsRequest, current: EtsRowsResponse) => Response | Promise<Response>;
  },
) {
  let stored: EtsRowsResponse = {
    bibliographicCitation: DATASET_CITATION,
    author: DATASET_AUTHOR,
    rows: rows.map((row) => ({ ...row })),
  };
  stubApi(
    () => Response.json(stored),
    (body) => {
      if (options?.patch) {
        return options.patch(body, stored);
      }
      const nextRows = stored.rows.map((row) => ({ ...row }));
      for (const patch of body.edits) {
        nextRows[patch.row_index] = applyRowEdits(nextRows[patch.row_index], patch.fields);
      }
      stored = { ...stored, rows: nextRows };
      return Response.json(stored);
    },
  );
  return () => stored;
}

function renderPage(path = `/jobs/${JOB_ID}`) {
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
  return [...list.querySelectorAll(".results-field")].map((field) => {
    const label = field.querySelector("dt")?.textContent ?? "";
    const dd = field.querySelector("dd");
    const control = dd?.querySelector<HTMLInputElement | HTMLTextAreaElement>("input, textarea");
    const valueText = control ? control.value || "Empty" : (dd?.textContent ?? "");
    const warningText = control
      ? [...(dd?.querySelectorAll(".results-field-warning") ?? [])]
          .map((node) => node.textContent ?? "")
          .join("")
      : "";
    return [label, control ? `${valueText}${warningText}` : valueText];
  });
}

async function savedText(call: number): Promise<{ name: string; type: string; text: string }> {
  const [name, blob] = vi.mocked(saveFile).mock.calls[call];
  const bytes = new Uint8Array(await blob.arrayBuffer());
  // fatal: invalid UTF-8 throws instead of turning into replacement characters.
  return { name, type: blob.type, text: new TextDecoder("utf-8", { fatal: true }).decode(bytes) };
}

afterEach(() => {
  cleanup();
  setApiKey("test-key", false);
  vi.mocked(saveFile).mockClear();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("JobDetailPage results", () => {
  it("shows one row per ETS row with taxon, trait, reported value and flag", async () => {
    stubRows([
      etsRow(),
      etsRow({ measurementID: "2", scientificName: null, verbatimScientificName: "Sorex sp." }),
    ]);
    renderPage();
    const rows = await bodyRows();
    expect(rows).toHaveLength(2);
    const cells = within(rows[0])
      .getAllByRole("cell")
      .map((cell) => cell.textContent);
    expect(cells).toEqual(["1", "Mus musculus", "body mass", "21.5 g", "None", "▸ 20 fields"]);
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

  it("shows the printed trait and value, not a trait list's standardized ones", async () => {
    stubRows([
      etsRow({ traitID: "T1", traitName: "Body mass", traitValue: "0.0215", traitUnit: "kg" }),
    ]);
    renderPage();
    const [row] = await bodyRows();
    expect(within(row).getByText("body mass")).toBeDefined();
    expect(within(row).getByText("21.5 g")).toBeDefined();
    expect(within(row).queryByText("Body mass")).toBeNull();
    expect(within(row).queryByText("0.0215 kg")).toBeNull();
    expect(screen.getByRole("columnheader", { name: "Verbatim trait name" })).toBeDefined();
    expect(screen.queryByRole("columnheader", { name: "Normalized value" })).toBeNull();
  });

  it("flags a row with one warning, as text, and explains it in the field list", async () => {
    stubRows([etsRow({ warnings: "not_numeric:age" })]);
    renderPage();
    const [row] = await bodyRows();
    const flag = within(row).getAllByRole("cell")[4];
    expect(flag.textContent).toBe("⚑ 1 warning");
    // Not a disclosure: the field list explains each warning.
    expect(flag.querySelector("details, summary, button")).toBeNull();
    expect(screen.getByText("1 row of 1 flagged.")).toBeDefined();

    fireEvent.click(within(row).getByRole("button", { name: /fields of observation 1/ }));
    expect(new Map(listedFields()).get("Age")).toBe(
      "Empty⚑ The age is not a number. The printed text is kept.",
    );
  });

  it("lists an unverified name without flagging the row", async () => {
    stubRows([
      etsRow({ warnings: "not_verified:scientificName" }),
      etsRow({ measurementID: "2", warnings: "not_numeric:age" }),
    ]);
    renderPage();
    const [row] = await bodyRows();
    expect(within(row).getAllByRole("cell")[4].textContent).toBe("Name not verified");
    expect(within(row).queryByText("⚑", { exact: false })).toBeNull();
    expect(screen.getByText("1 row of 2 flagged.")).toBeDefined();

    fireEvent.click(screen.getByRole("checkbox", { name: "Hide flagged rows" }));
    const visible = await bodyRows();
    expect(visible).toHaveLength(1);
    expect(within(visible[0]).getByRole("button", { name: /^Show evidence/ }).textContent).toBe(
      "1",
    );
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
    fireEvent.click(within(row).getByRole("button", { name: /fields of observation 1/ }));
    const fields = listedFields();
    // Each code once, after the last field.
    expect(fields.at(-1)).toEqual(["Other warnings", "⚑ no_colon⚑ new_kind:notAColumn"]);
    expect(fields.filter(([label]) => label === "Other warnings")).toHaveLength(1);
  });

  it("has no other warnings item when every code names a field", async () => {
    stubRows([etsRow({ warnings: "not_numeric:age" })]);
    renderPage();
    const [row] = await bodyRows();
    fireEvent.click(within(row).getByRole("button", { name: /fields of observation 1/ }));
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

    fireEvent.click(screen.getByRole("checkbox", { name: "Hide flagged rows" }));
    const visible = await bodyRows();
    expect(visible).toHaveLength(1);
    // The row keeps its observation number.
    expect(within(visible[0]).getByRole("button", { name: /^Show evidence/ }).textContent).toBe(
      "2",
    );
    expect(screen.getByText("2 rows hidden. Showing 1 of 3.").getAttribute("role")).toBe("status");

    fireEvent.click(screen.getByRole("button", { name: "Download CSV" }));
    const { text } = await savedText(0);
    expect(text.split("\r\n").filter((line) => line !== "")).toHaveLength(4);
  });

  it("says when every row is hidden", async () => {
    stubRows([etsRow({ warnings: "not_numeric:age" })]);
    renderPage();
    await bodyRows();
    fireEvent.click(screen.getByRole("checkbox", { name: "Hide flagged rows" }));
    expect(screen.queryByRole("table")).toBeNull();
    expect(screen.getByText(/Every observation is flagged/)).toBeDefined();
  });

  it("says that no observations were found", async () => {
    stubRows([]);
    renderPage();
    expect(await screen.findByText("No observations were found in this document.")).toBeDefined();
    expect(screen.queryByRole("table")).toBeNull();
    expect(screen.queryByRole("checkbox")).toBeNull();
  });

  it("opens a row's evidence from its button and from a click on the row", async () => {
    stubRows([etsRow(), etsRow({ measurementID: "2", warnings: "not_numeric:age" })]);
    const { router } = renderPage();
    const rows = await bodyRows();

    const button = within(rows[1]).getByRole("button", {
      name: "Show evidence for observation 2",
    });
    fireEvent.click(button);
    expect(router.state.location.search).toBe("?observation=1");
    expect(
      await screen.findByRole("heading", { name: "Evidence for observation 2" }),
    ).toBeDefined();
    const selected = (await bodyRows())[1];
    expect(selected.getAttribute("aria-current")).toBe("true");

    fireEvent.click(within((await bodyRows())[0]).getByText("Mus musculus"));
    expect(router.state.location.search).toBe("?observation=0");
  });

  it("opens evidence from a click on the flag text, like the rest of the row", async () => {
    stubRows([etsRow({ warnings: "not_numeric:age" })]);
    const { router } = renderPage();
    const [row] = await bodyRows();
    fireEvent.click(within(row).getByText("1 warning"));
    expect(router.state.location.search).toBe("?observation=0");
  });

  it("lists all annotation columns plus filled ETS columns in order when expanded", async () => {
    stubRows([
      etsRow({
        traitID: "T1",
        lifeStage: "adult",
        sex: "",
        individualCount: "   ",
        aggregateMeasure: false,
        measurementRemarks: "line 1\nline 2",
        verbatimLocality: "Åland",
        warnings: "not_numeric:age",
      }),
    ]);
    renderPage();
    const [row] = await bodyRows();
    const toggle = within(row).getByRole("button", { name: "23 fields of observation 1" });
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(fieldList(1)).toBeNull();

    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    const rows = await bodyRows();
    expect(rows).toHaveLength(2);
    expect(toggle.getAttribute("aria-controls")).toBe(rows[1].id);
    const fields = new Map(listedFields());
    expect(fields.get("Trait ID")).toBe("T1");
    expect(fields.get("Verbatim trait name")).toBe("body mass");
    expect(fields.get("Scientific name")).toBe("Mus musculus");
    expect(fields.get("Verbatim scientific name")).toBe("M. musculus");
    expect(fields.get("Verbatim trait value")).toBe("21.5");
    expect(fields.get("Verbatim trait unit")).toBe("g");
    expect(fields.get("Life stage")).toBe("adult");
    // Empty annotation columns stay visible for editing.
    expect(fields.get("Sex")).toBe("Empty");
    expect(fields.get("Individual count")).toBe("Empty");
    expect(fields.get("Measurement method")).toBe("Empty");
    expect(fields.get("Measurement accuracy")).toBe("Empty");
    // Non-annotation empty columns stay hidden unless named by a warning.
    expect(fields.get("Age")).toBe("Empty⚑ The age is not a number. The printed text is kept.");
    expect(fields.get("Measurement remarks")).toBe("line 1\nline 2");
    expect(fields.get("Aggregate measure")).toBe("No");
    expect(fields.get("Measurement ID")).toBe("1");
    expect(fields.get("References")).toBe("a".repeat(64));
    expect(fields.get("Verbatim locality")).toBe("Åland");
    expect(within(rows[1]).queryByText("Habitat")).toBeNull();
    expect(within(rows[1]).queryByText("Warnings")).toBeNull();

    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(await bodyRows()).toHaveLength(1);
  });

  it("auto-saves edited fields, persists across reload, and exports edited CSV and JSON", async () => {
    const getStored = stubRows([etsRow()]);
    const firstRender = renderPage();
    const [row] = await bodyRows();
    fireEvent.click(within(row).getByRole("button", { name: /fields of observation 1/ }));

    const methodInput = screen.getByLabelText("Measurement method");
    fireEvent.change(methodInput, { target: { value: "digital calipers" } });
    fireEvent.change(screen.getByLabelText("Sex"), { target: { value: "female" } });
    const valueInput = screen.getByLabelText("Verbatim trait value");
    fireEvent.change(valueInput, { target: { value: "22.0" } });
    // Blur flushes the batched edits immediately without waiting for debounce.
    fireEvent.blur(valueInput);

    expect(await screen.findByText("All changes saved")).toBeDefined();
    expect(within((await bodyRows())[0]).getByText("22.0 g")).toBeDefined();

    const patches = fetchMock.mock.calls.filter(
      ([path, init]) => String(path).endsWith("/ets") && init?.method === "PATCH",
    );
    expect(patches).toHaveLength(1);
    expect(getStored().rows[0]).toMatchObject({
      measurementMethod: "digital calipers",
      sex: "female",
      verbatimTraitValue: "22.0",
    });

    // Simulate a full page reload (fresh QueryClient and router mount).
    firstRender.client.clear();
    cleanup();
    renderPage();

    const [reloadedRow] = await bodyRows();
    expect(within(reloadedRow).getByText("22.0 g")).toBeDefined();
    fireEvent.click(within(reloadedRow).getByRole("button", { name: /fields of observation 1/ }));
    expect((screen.getByLabelText("Measurement method") as HTMLInputElement).value).toBe(
      "digital calipers",
    );
    expect((screen.getByLabelText("Sex") as HTMLInputElement).value).toBe("female");
    expect((screen.getByLabelText("Verbatim trait value") as HTMLInputElement).value).toBe("22.0");

    fireEvent.click(screen.getByRole("button", { name: "Download CSV" }));
    const csv = await savedText(0);
    expect(csv.text).toContain("digital calipers");
    expect(csv.text).toContain(",female,");
    expect(csv.text).toContain(",22.0,");

    fireEvent.click(screen.getByRole("button", { name: "Download JSON" }));
    const exported = JSON.parse((await savedText(1)).text) as { rows: EtsRow[] };
    expect(exported.rows[0].measurementMethod).toBe("digital calipers");
    expect(exported.rows[0].sex).toBe("female");
    expect(exported.rows[0].verbatimTraitValue).toBe("22.0");
  });

  it("debounces rapid edits into one automatic save without blur", async () => {
    stubRows([etsRow()]);
    renderPage();
    const [row] = await bodyRows();
    fireEvent.click(within(row).getByRole("button", { name: /fields of observation 1/ }));
    vi.useFakeTimers();

    fireEvent.change(screen.getByLabelText("Sex"), { target: { value: "f" } });
    fireEvent.change(screen.getByLabelText("Sex"), { target: { value: "fe" } });
    fireEvent.change(screen.getByLabelText("Sex"), { target: { value: "female" } });
    expect(screen.getByText("Saving changes…")).toBeDefined();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(AUTOSAVE_DEBOUNCE_MS + 50);
    });
    const patches = fetchMock.mock.calls.filter(
      ([path, init]) => String(path).endsWith("/ets") && init?.method === "PATCH",
    );
    expect(patches).toHaveLength(1);
    expect(JSON.parse(String(patches[0][1]?.body))).toEqual({
      edits: [{ row_index: 0, fields: { sex: "female" } }],
    });
    expect(screen.getByText("All changes saved")).toBeDefined();
  });

  it("shows an error and lets the user retry when auto-save fails", async () => {
    let shouldFail = true;
    stubRows([etsRow()], {
      patch: (body, current) => {
        if (shouldFail) {
          return Response.json(
            { detail: { code: "storage_unavailable", message: "Storage down" } },
            { status: 503 },
          );
        }
        const nextRows = current.rows.map((row) => ({ ...row }));
        for (const patch of body.edits) {
          nextRows[patch.row_index] = applyRowEdits(nextRows[patch.row_index], patch.fields);
        }
        return Response.json({ ...current, rows: nextRows });
      },
    });
    renderPage();
    const [row] = await bodyRows();
    fireEvent.click(within(row).getByRole("button", { name: /fields of observation 1/ }));

    const input = screen.getByLabelText("Measurement method");
    fireEvent.change(input, { target: { value: "ruler" } });
    fireEvent.blur(input);

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("Changes could not be saved.");
    expect((input as HTMLInputElement).value).toBe("ruler");

    shouldFail = false;
    fireEvent.click(screen.getByRole("button", { name: "Retry save" }));
    expect(await screen.findByText("All changes saved")).toBeDefined();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("validates non-empty verbatimTraitName locally without sending invalid blank edits", async () => {
    stubRows([etsRow()]);
    renderPage();
    const [row] = await bodyRows();
    fireEvent.click(within(row).getByRole("button", { name: /fields of observation 1/ }));

    const traitInput = screen.getByLabelText("Verbatim trait name");
    fireEvent.change(traitInput, { target: { value: "   " } });
    fireEvent.blur(traitInput);

    expect(screen.getByRole("alert").textContent).toContain("Verbatim trait name cannot be empty.");
    expect(
      fetchMock.mock.calls.filter(
        ([path, init]) => String(path).endsWith("/ets") && init?.method === "PATCH",
      ),
    ).toHaveLength(0);

    fireEvent.change(traitInput, { target: { value: "adult mass" } });
    fireEvent.blur(traitInput);
    expect(await screen.findByText("All changes saved")).toBeDefined();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("preserves newer keystrokes typed while an earlier save is still in flight", async () => {
    const resolvers: Array<() => void> = [];
    const applied: string[] = [];
    let currentRows = [etsRow()];
    stubRows([etsRow()], {
      patch: (body) =>
        new Promise<Response>((resolve) => {
          const next = body.edits[0].fields.measurementMethod ?? "";
          applied.push(next);
          resolvers.push(() => {
            currentRows = [applyRowEdits(currentRows[0], body.edits[0].fields)];
            resolve(
              Response.json({
                bibliographicCitation: DATASET_CITATION,
                author: DATASET_AUTHOR,
                rows: currentRows,
              }),
            );
          });
        }),
    });
    renderPage();
    const [row] = await bodyRows();
    fireEvent.click(within(row).getByRole("button", { name: /fields of observation 1/ }));

    const input = screen.getByLabelText("Measurement method") as HTMLInputElement;
    fireEvent.change(input, { target: { value: "calip" } });
    fireEvent.blur(input);
    await waitFor(() => expect(resolvers).toHaveLength(1));

    // User keeps typing while the first PATCH is in flight.
    fireEvent.change(input, { target: { value: "calipers" } });
    await act(async () => {
      resolvers[0]();
    });
    // The stale first response must not overwrite "calipers" with "calip".
    expect(input.value).toBe("calipers");
    await waitFor(() => expect(resolvers).toHaveLength(2));
    await act(async () => {
      resolvers[1]();
    });
    expect(await screen.findByText("All changes saved")).toBeDefined();
    expect(applied).toEqual(["calip", "calipers"]);
    expect(input.value).toBe("calipers");
  });

  it("clears Saving status and excludes blank verbatimTraitName from exports when cleared mid-debounce", async () => {
    stubRows([etsRow()]);
    renderPage();
    const [row] = await bodyRows();
    fireEvent.click(within(row).getByRole("button", { name: /fields of observation 1/ }));
    vi.useFakeTimers();

    const traitInput = screen.getByLabelText("Verbatim trait name");
    fireEvent.change(traitInput, { target: { value: "b" } });
    expect(screen.getByText("Saving changes…")).toBeDefined();

    // Clearing the required field cancels the pending save and must not leave "Saving changes…" stuck.
    fireEvent.change(traitInput, { target: { value: "" } });
    expect(screen.queryByText("Saving changes…")).toBeNull();
    expect(screen.getByText("Fix invalid fields to save all changes.")).toBeDefined();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(AUTOSAVE_DEBOUNCE_MS + 50);
    });
    expect(
      fetchMock.mock.calls.filter(
        ([path, init]) => String(path).endsWith("/ets") && init?.method === "PATCH",
      ),
    ).toHaveLength(0);

    // Downloading while verbatimTraitName is cleared keeps the valid persisted value in exports.
    fireEvent.click(screen.getByRole("button", { name: "Download JSON" }));
    const exported = JSON.parse((await savedText(0)).text) as { rows: EtsRow[] };
    expect(exported.rows[0].verbatimTraitName).toBe("body mass");
  });

  it("flushes pending edits on SPA unmount without keepalive and updates query cache", async () => {
    const getStored = stubRows([etsRow()]);
    const { client, router } = renderPage();
    const [row] = await bodyRows();
    fireEvent.click(within(row).getByRole("button", { name: /fields of observation 1/ }));

    fireEvent.change(screen.getByLabelText("Measurement method"), {
      target: { value: "microbalance" },
    });
    // Unmount mid-debounce (simulating SPA navigation away).
    cleanup();
    await waitFor(() => expect(getStored().rows[0].measurementMethod).toBe("microbalance"));
    const patches = fetchMock.mock.calls.filter(
      ([path, init]) => String(path).endsWith("/ets") && init?.method === "PATCH",
    );
    expect(patches).toHaveLength(1);
    expect(patches[0][1]?.keepalive).toBeUndefined();
    expect(
      (client.getQueryData(resultsQueryKey(JOB_ID)) as EtsRowsResponse | undefined)?.rows[0]
        .measurementMethod,
    ).toBe("microbalance");
    void router;
  });

  it("merges in-flight and dirty edits into a keepalive PATCH on pagehide", async () => {
    let resolveFirst: (() => void) | undefined;
    stubRows([etsRow()], {
      patch: (body, current) => {
        if (resolveFirst === undefined) {
          return new Promise<Response>((resolve) => {
            resolveFirst = () => resolve(Response.json(current));
          });
        }
        return Response.json({
          ...current,
          rows: [applyRowEdits(current.rows[0], body.edits[0].fields)],
        });
      },
    });
    renderPage();
    const [row] = await bodyRows();
    fireEvent.click(within(row).getByRole("button", { name: /fields of observation 1/ }));

    const methodInput = screen.getByLabelText("Measurement method");
    fireEvent.change(methodInput, { target: { value: "calipers" } });
    fireEvent.blur(methodInput);
    await waitFor(() => expect(resolveFirst).toBeDefined());

    // Queue a second edit on another column while the first PATCH is still in flight.
    fireEvent.change(screen.getByLabelText("Sex"), { target: { value: "female" } });
    window.dispatchEvent(new Event("pagehide"));

    const patches = fetchMock.mock.calls.filter(
      ([path, init]) => String(path).endsWith("/ets") && init?.method === "PATCH",
    );
    expect(patches).toHaveLength(2);
    expect(patches[1][1]?.keepalive).toBe(true);
    expect(JSON.parse(String(patches[1][1]?.body))).toEqual({
      edits: [{ row_index: 0, fields: { measurementMethod: "calipers", sex: "female" } }],
    });
    resolveFirst?.();
  });

  it("does not fire an extra PATCH on unmount after API key rejection or forget", async () => {
    setApiKey("valid-key", false);
    stubRows([etsRow()], {
      patch: () => {
        clearApiKey("rejected");
        return Response.json(
          { detail: { code: "unauthorized", message: "Invalid key" } },
          { status: 401 },
        );
      },
    });
    renderPage();
    const [row] = await bodyRows();
    fireEvent.click(within(row).getByRole("button", { name: /fields of observation 1/ }));

    const input = screen.getByLabelText("Measurement method");
    fireEvent.change(input, { target: { value: "ruler" } });
    fireEvent.blur(input);
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("API key was rejected");
    expect(screen.queryByRole("button", { name: "Retry save" })).toBeNull();
    const unload = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(unload);
    expect(unload.defaultPrevented).toBe(false);

    cleanup();
    const patches = fetchMock.mock.calls.filter(
      ([path, init]) => String(path).endsWith("/ets") && init?.method === "PATCH",
    );
    expect(patches).toHaveLength(1);
  });

  it.each([
    { status: 404, code: "job_not_found", text: "no longer available" },
    { status: 409, code: "job_not_done", text: "cannot be edited" },
  ])(
    "hides Retry save and does not block unload on HTTP $status",
    async ({ status, code, text }) => {
      stubRows([etsRow()], {
        patch: () => Response.json({ detail: { code, message: "blocked" } }, { status }),
      });
      renderPage();
      const [row] = await bodyRows();
      fireEvent.click(within(row).getByRole("button", { name: /fields of observation 1/ }));

      const input = screen.getByLabelText("Measurement method");
      fireEvent.change(input, { target: { value: "ruler" } });
      fireEvent.blur(input);

      const alert = await screen.findByRole("alert");
      expect(alert.textContent).toContain(text);
      expect(screen.queryByRole("button", { name: "Retry save" })).toBeNull();

      const unload = new Event("beforeunload", { cancelable: true });
      window.dispatchEvent(unload);
      expect(unload.defaultPrevented).toBe(false);
    },
  );

  it("chunks row patches at the 1000-row API limit", () => {
    expect(chunkRowPatches([])).toEqual([]);
    const exact = Array.from({ length: MAX_EDITS_PER_PATCH }, (_, row_index) => ({
      row_index,
      fields: { sex: "female" },
    }));
    expect(chunkRowPatches(exact).map((c) => c.length)).toEqual([MAX_EDITS_PER_PATCH]);
    const overflow = Array.from({ length: MAX_EDITS_PER_PATCH * 2 + 5 }, (_, row_index) => ({
      row_index,
      fields: { sex: "male" },
    }));
    const chunks = chunkRowPatches(overflow);
    expect(chunks.map((c) => c.length)).toEqual([MAX_EDITS_PER_PATCH, MAX_EDITS_PER_PATCH, 5]);
    expect(chunks[2][0]?.row_index).toBe(MAX_EDITS_PER_PATCH * 2);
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
    fireEvent.click(within(row).getByRole("button", { name: /fields of observation 1/ }));
    const fields = new Map(listedFields());
    // An informational code is explained without the flag mark. A known code shows only its
    // explanation: the code itself is in the CSV.
    expect(fields.get("Scientific name")).toBe(
      "Mus musculusThe scientific name is the model's reading. No taxonomy lookup has confirmed it.",
    );
    expect(fields.get("Age")).toBe("about 3⚑ The age is not a number. The printed text is kept.");
    // One code that names three columns marks each of them.
    for (const label of ["Year", "Month", "Day"]) {
      expect(fields.get(label)).toContain(
        "⚑ The year, month, and day together are not a calendar day.",
      );
    }
    // The adapter left the column empty, and the warning says why.
    expect(fields.get("Basis of record")).toBe(
      "Empty⚑ The basis of record is not one of the accepted values. The column is left empty.",
    );
    // A kind the UI does not know is shown as its code.
    expect(fields.get("Habitat")).toBe("Empty⚑ new_kind:habitat");
    // The flag sign is not read out: the text says what is wrong.
    const mark = within(fieldList(1) as HTMLElement).getByText("new_kind:habitat").parentElement;
    expect(mark?.querySelector('[aria-hidden="true"]')?.textContent).toBe("⚑ ");
  });

  it("expands a row without opening its evidence, and opens evidence without expanding", async () => {
    stubRows([etsRow(), etsRow({ measurementID: "2" })]);
    const { router } = renderPage();
    const [first] = await bodyRows();
    fireEvent.click(within(first).getByRole("button", { name: /fields of observation 1/ }));
    expect(router.state.location.search).toBe("");
    // A click in the field list does not open the evidence either.
    fireEvent.click(screen.getByText("Verbatim scientific name"));
    expect(router.state.location.search).toBe("");

    const second = (await bodyRows())[2];
    fireEvent.click(
      within(second).getByRole("button", { name: "Show evidence for observation 2" }),
    );
    expect(router.state.location.search).toBe("?observation=1");
    expect(
      await screen.findByRole("heading", { name: "Evidence for observation 2" }),
    ).toBeDefined();
    // The first row stays expanded beside the evidence, and the second was not expanded.
    const rows = await bodyRows();
    expect(rows).toHaveLength(3);
    expect(
      within(rows[2])
        .getByRole("button", { name: /fields of observation 2/ })
        .getAttribute("aria-expanded"),
    ).toBe("false");
  });

  it("keeps a row expanded when flagged rows are hidden and shown again", async () => {
    stubRows([etsRow({ warnings: "not_numeric:age" }), etsRow({ measurementID: "2" })]);
    renderPage();
    const [flagged] = await bodyRows();
    fireEvent.click(within(flagged).getByRole("button", { name: /fields of observation 1/ }));
    const hide = screen.getByRole("checkbox", { name: "Hide flagged rows" });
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
          bibliographicCitation: DATASET_CITATION,
          author: DATASET_AUTHOR,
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
    fireEvent.click(within(second).getByRole("button", { name: /fields of observation 2/ }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Hide flagged rows" }));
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
      (screen.getByRole("checkbox", { name: "Hide flagged rows" }) as HTMLInputElement).checked,
    ).toBe(false);
  });

  it("downloads the CSV in API column order, UTF-8, with RFC 4180 quoting", async () => {
    stubRows([
      etsRow({
        verbatimScientificName: 'Sorex "araneus", juv.',
        measurementRemarks: "line 1\nline 2",
        verbatimLocality: "Åland",
        warnings: "not_a_date:year,month,day | not_numeric:age",
        aggregateMeasure: true,
      }),
    ]);
    renderPage();
    await bodyRows();
    fireEvent.click(screen.getByRole("button", { name: "Download CSV" }));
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
    expect(header.slice(-2)).toEqual(["bibliographicCitation", "author"]);
    expect(text).toContain('"Sorex ""araneus"", juv."');
    expect(text).toContain('"line 1\nline 2"');
    expect(text).toContain("Åland");
    expect(text).toContain('"not_a_date:year,month,day | not_numeric:age"');
    expect(text).toContain(",true,");
    expect(text).toContain(`,${DATASET_CITATION},${DATASET_AUTHOR}\r\n`);
    expect(text.endsWith("\r\n")).toBe(true);
  });

  it("downloads the JSON body as returned", async () => {
    const rows = [etsRow({ warnings: "not_numeric:age" }), etsRow({ measurementID: "2" })];
    stubRows(rows);
    renderPage();
    await bodyRows();
    fireEvent.click(screen.getByRole("button", { name: "Download JSON" }));
    const { name, type, text } = await savedText(0);
    expect(name).toBe(`study-${JOB_ID}.json`);
    expect(type).toBe("application/json");
    expect(JSON.parse(text)).toEqual({
      bibliographicCitation: DATASET_CITATION,
      author: DATASET_AUTHOR,
      rows,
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
    expect(screen.queryByRole("button", { name: /Download/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    // artifact_invalid is final: one request, no retries.
    expect(fetchMock.mock.calls.filter(([url]) => String(url).endsWith("/ets"))).toHaveLength(1);
  });

  it("retries a 503, then offers to try again, and recovers", async () => {
    vi.useFakeTimers();
    let available = false;
    stubApi(() =>
      available
        ? Response.json({
            bibliographicCitation: DATASET_CITATION,
            author: DATASET_AUTHOR,
            rows: [etsRow()],
          })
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
    expect(screen.queryByRole("button", { name: /Download/ })).toBeNull();

    available = true;
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10);
    });
    expect(screen.getByRole("table")).toBeDefined();
  });
});
