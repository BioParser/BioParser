import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { CancelledJobFullResponse, JobList, JobStatus } from "../api/client";
import { jobQueryKey } from "../api/keys";
import { JobDetailPage } from "./JobDetailPage";

const metadata = {
  job_id: "abc",
  display_name: "study.pdf",
  title: null,
  parser: "mineru",
  extractor: "default",
  created_at: "2026-11-10T10:00:00Z",
  document_checksum: "a".repeat(64),
  parsing_started_at: null,
  parsed_at: null,
  extracting_started_at: null,
  finished_at: null,
};

type Stage = "queued" | "parsing" | "parsed" | "extracting";

function job(status: JobStatus): JobList[number] {
  if (status === "failed") {
    return { ...metadata, status, error: { code: "parse_failed" }, failed_stage: "parsing" };
  }
  if (status === "cancelled") return cancelled("queued");
  return { ...metadata, status, waiting_for: null, waiting_since: null };
}

function cancelled(stage: Stage): JobList[number] {
  return { ...metadata, status: "cancelled", cancelled_stage: stage };
}

// The cancel's body: the full job as the cancel left it, with the time it ended.
function cancelBody(stage: Stage): CancelledJobFullResponse {
  return {
    ...metadata,
    status: "cancelled",
    cancelled_stage: stage,
    finished_at: "2026-11-10T10:02:00Z",
  };
}

const clients: QueryClient[] = [];
afterEach(() => {
  cleanup();
  for (const client of clients.splice(0)) client.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function statusText(status: JobStatus): string {
  if (status === "failed") return "Failed while parsing";
  return status.charAt(0).toUpperCase() + status.slice(1);
}

function chip(name: string) {
  return screen.findByText(name, { selector: ".insp-chip" });
}

function renderPage() {
  // jsdom has no dialog methods. The question focuses Keep the job; leave that alone.
  HTMLDialogElement.prototype.showModal = function showModal() {
    this.setAttribute("open", "");
  };
  HTMLDialogElement.prototype.close = function close() {
    this.removeAttribute("open");
  };
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  }));
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity } },
  });
  clients.push(client);
  const router = createMemoryRouter([{ path: "/jobs/:jobId", element: <JobDetailPage /> }], {
    initialEntries: ["/jobs/abc"],
  });
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return client;
}

// GET answers with `stored()`, so a test can change what the job is now. POST answers with
// `cancel`.
function stubApi(stored: () => JobList[number], cancel: () => Response) {
  const fetchMock = vi.fn<typeof fetch>(async (path, init) => {
    if (init?.method === "POST") return cancel();
    if (String(path).endsWith("/ets")) {
      return Response.json({
        bibliographicCitation: metadata.document_checksum,
        author: "BioParser",
        rows: [],
      });
    }
    return Response.json(stored());
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function cancelCalls(fetchMock: ReturnType<typeof stubApi>) {
  return fetchMock.mock.calls.filter(([, init]) => init?.method === "POST");
}

function errorBody(status: number, code: string): Response {
  return Response.json({ detail: { code, message: "Refused" } }, { status });
}

async function openCancel() {
  fireEvent.click(await screen.findByRole("button", { name: "More actions" }));
  fireEvent.click(screen.getByRole("menuitem", { name: "Cancel job" }));
}

async function confirmCancel() {
  await openCancel();
  fireEvent.click(screen.getByRole("button", { name: "Cancel job" }));
}

describe("Cancelling a job", () => {
  it.each(["done", "failed", "cancelled"] as const)(
    "offers no cancel for a %s job",
    async (status) => {
      stubApi(
        () => job(status),
        () => errorBody(409, "job_already_finished"),
      );
      renderPage();
      await chip(statusText(status));
      fireEvent.click(screen.getByRole("button", { name: "More actions" }));
      expect(screen.queryByRole("menuitem", { name: "Cancel job" })).toBeNull();
      expect(screen.getByRole("menuitem", { name: "Delete job" })).toBeDefined();
    },
  );

  it.each(["queued", "parsing", "parsed", "extracting"] as const)(
    "asks before it cancels a %s job",
    async (status) => {
      const fetchMock = stubApi(
        () => job(status),
        () => Response.json(cancelBody(status)),
      );
      renderPage();

      await openCancel();

      const keep = screen.getByRole("button", { name: "Keep the job" });
      expect(document.activeElement).toBe(keep);
      expect(keep.getAttribute("aria-describedby")).toBe("job-confirm-question");
      expect(screen.getByText(/its result is not used/)).toBeDefined();
      expect(cancelCalls(fetchMock)).toHaveLength(0);
    },
  );

  it("keeps the job when the question is dismissed", async () => {
    const fetchMock = stubApi(
      () => job("parsing"),
      () => Response.json(cancelBody("parsing")),
    );
    renderPage();

    await openCancel();
    fireEvent.click(screen.getByRole("button", { name: "Keep the job" }));

    expect(document.activeElement).toBe(screen.getByRole("button", { name: "More actions" }));
    expect(screen.queryByText(/its result is not used/)).toBeNull();
    expect(cancelCalls(fetchMock)).toHaveLength(0);
    expect(screen.getByText("Parsing", { selector: ".insp-chip" })).toBeDefined();
  });

  it("applies the response to the job it has, without loading it again", async () => {
    // The API would still say parsing: only the cancel's response says cancelled.
    const fetchMock = stubApi(
      () => job("parsing"),
      () => Response.json(cancelBody("parsing")),
    );
    const client = renderPage();

    await confirmCancel();

    await chip("Cancelled");
    expect(screen.getByText("The job was cancelled while the PDF was being parsed.")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "More actions" }));
    expect(screen.queryByRole("menuitem", { name: "Cancel job" })).toBeNull();
    expect(screen.getByRole("menuitem", { name: "Delete job" })).toBeDefined();
    const stages = within(screen.getByRole("list", { name: "Job progress" })).getAllByRole(
      "listitem",
    );
    const current = stages.find((li) => li.getAttribute("aria-current") === "step");
    expect(current?.textContent).toBe("Parsing, cancelled");
    expect(current?.className).toBe("cancelled");
    expect(cancelCalls(fetchMock).map(([path]) => path)).toEqual([
      "/api/jobs/abc/cancel?detail=full",
    ]);
    expect(screen.getByRole("heading", { name: "study.pdf" })).toBeDefined();
    expect(client.getQueryData(jobQueryKey("abc"))).toEqual(cancelBody("parsing"));
    const reads = fetchMock.mock.calls.filter(
      ([path, init]) => path === "/api/jobs/abc?detail=full" && init?.method !== "POST",
    );
    expect(reads).toHaveLength(1);
  });

  it("drops the wait of a job cancelled while it waited", async () => {
    stubApi(
      () => ({
        ...metadata,
        status: "queued",
        waiting_for: "parser",
        waiting_since: "2026-11-10T10:05:00Z",
      }),
      () => Response.json(cancelBody("queued")),
    );
    const client = renderPage();

    await screen.findByText(/Waiting for MinerU since/);
    await confirmCancel();

    await chip("Cancelled");
    expect(screen.queryByText(/Waiting for/)).toBeNull();
    expect(client.getQueryData(jobQueryKey("abc"))).toEqual(cancelBody("queued"));
  });

  it("keeps the cancel when a poll that was in flight answers after it", async () => {
    // The read held here began before the cancel and answers after it, with the job as it
    // was then.
    let hold = false;
    let release: (() => void) | undefined;
    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>(async (path, init) => {
        if (init?.method === "POST") return Response.json(cancelBody("parsing"));
        if (String(path).endsWith("/ets")) return Response.json({ rows: [] });
        if (hold) {
          hold = false;
          await new Promise<void>((resolve) => {
            release = resolve;
          });
        }
        return Response.json(job("parsing"));
      }),
    );
    const client = renderPage();
    await chip("Parsing");
    hold = true;
    void client.refetchQueries({ queryKey: jobQueryKey("abc"), exact: true });
    await waitFor(() => expect(release).toBeDefined());

    await confirmCancel();
    await chip("Cancelled");
    await act(async () => {
      release?.();
      await new Promise((resolve) => setTimeout(resolve, 20));
    });

    expect(screen.getByText("Cancelled", { selector: ".insp-chip" })).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "More actions" }));
    expect(screen.queryByRole("menuitem", { name: "Cancel job" })).toBeNull();
    expect(client.getQueryData(jobQueryKey("abc"))).toEqual(cancelBody("parsing"));
  });

  it("says the job finished first when the cancel comes too late", async () => {
    let now = job("extracting");
    const fetchMock = stubApi(
      () => now,
      () => {
        now = { ...metadata, status: "done", waiting_for: null, waiting_since: null };
        return errorBody(409, "job_already_finished");
      },
    );
    renderPage();

    await confirmCancel();

    await chip("Done");
    expect(
      screen.getByText(
        "The job finished before it could be cancelled, so it keeps its done status.",
      ),
    ).toBeDefined();
    expect(screen.queryByRole("alert")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "More actions" }));
    expect(screen.queryByRole("menuitem", { name: "Cancel job" })).toBeNull();
    // The page loaded the job again to show how it ended.
    const reads = fetchMock.mock.calls.filter(
      ([path, init]) => path === "/api/jobs/abc?detail=full" && init?.method !== "POST",
    );
    expect(reads.length).toBeGreaterThanOrEqual(2);
  });

  it("keeps the question open with an error when the cancel fails", async () => {
    stubApi(
      () => job("queued"),
      () => errorBody(503, "database_unavailable"),
    );
    renderPage();

    await confirmCancel();

    expect((await screen.findByRole("alert")).textContent).toBe(
      "The job could not be cancelled. Try again.",
    );
    expect(screen.getByRole("button", { name: "Keep the job" })).toBeDefined();
    expect(screen.getByText("Queued", { selector: ".insp-chip" })).toBeDefined();
  });

  it("shows a job cancelled while it waited to be extracted", async () => {
    stubApi(
      () => cancelled("parsed"),
      () => errorBody(409, "job_already_finished"),
    );
    renderPage();

    await chip("Cancelled");
    expect(
      screen.getByText("The job was cancelled while the job was waiting to be extracted."),
    ).toBeDefined();
    const stages = within(screen.getByRole("list", { name: "Job progress" })).getAllByRole(
      "listitem",
    );
    expect(stages.find((li) => li.getAttribute("aria-current") === "step")?.textContent).toBe(
      "Parsed, cancelled",
    );
  });
});
