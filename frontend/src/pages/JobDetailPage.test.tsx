import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { JobStatusResponse } from "../api/client";
import { JOB_STATUS_LABELS } from "../jobStatus";
import { JobDetailPage } from "./JobDetailPage";

const metadata = {
  job_id: "abc",
  display_name: "study.pdf",
  parser: "mineru",
  extractor: "default",
  created_at: "2026-11-10T10:00:00Z",
  document_checksum: "a".repeat(64),
};
const clients: QueryClient[] = [];
afterEach(() => {
  cleanup();
  for (const client of clients) client.clear();
  clients.length = 0;
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function stubLayout() {
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches: true,
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  }));
  class ResizeObserverStub {
    observe = vi.fn();
    unobserve = vi.fn();
    disconnect = vi.fn();
  }
  window.ResizeObserver = ResizeObserverStub as unknown as typeof ResizeObserver;
}

function renderPage() {
  stubLayout();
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
  return router;
}

// A done job's page also loads its results, so /ets answers with an empty result.
function answer(path: RequestInfo | URL, job: object): Response {
  return String(path).endsWith("/ets") ? Response.json({ rows: [] }) : Response.json(job);
}

function stubJob(status: JobStatusResponse["status"]) {
  const fetchMock = vi.fn(async (path: RequestInfo | URL) => answer(path, { ...metadata, status }));
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

async function tick(ms = 10) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

const STAGE_INDEX = {
  queued: 1,
  parsing: 2,
  parsed: 3,
  extracting: 4,
  done: 5,
} as const;

describe("JobDetailPage", () => {
  it.each(["queued", "parsing", "parsed", "extracting"] as const)(
    "shows %s on the chip and the step caption",
    async (status) => {
      const fetchMock = stubJob(status);
      renderPage();
      await screen.findByRole("heading", { name: "study.pdf" });
      expect(screen.getByRole("status").textContent).toBe(JOB_STATUS_LABELS[status]);
      expect(
        screen.getByText(`Step ${STAGE_INDEX[status]} of 5, ${JOB_STATUS_LABELS[status]}.`),
      ).toBeDefined();
      const stages = within(screen.getByRole("list", { name: "Job progress" })).getAllByRole(
        "listitem",
      );
      expect(stages).toHaveLength(5);
      expect(screen.queryByRole("region", { name: "Results" })).toBeNull();
      expect(fetchMock.mock.calls.length).toBe(1);
    },
  );

  it("shows a done job's results and no step bar", async () => {
    const fetchMock = stubJob("done");
    renderPage();
    expect((await screen.findByText("Done")).getAttribute("role")).toBe("status");
    expect(screen.queryByRole("list", { name: "Job progress" })).toBeNull();
    expect(screen.getByRole("region", { name: "Results" })).toBeDefined();
    expect(fetchMock.mock.calls.length).toBe(2);
  });

  it("shows the file, job ID, parser, extractor and creation time", async () => {
    stubJob("queued");
    renderPage();
    await screen.findByRole("heading", { name: "study.pdf" });
    expect(screen.getByText("abc")).toBeDefined();
    expect(screen.getByText("mineru")).toBeDefined();
    expect(screen.getByText("default")).toBeDefined();
    expect(document.querySelector("time")?.dateTime).toBe(metadata.created_at);
  });

  it.each([
    ["queued", "parser", "MinerU"],
    ["parsing", "parser", "MinerU"],
    ["parsed", "extractor", "the extraction model"],
  ] as const)(
    "shows that a %s job waits for the %s and since when",
    async (status, waiting, service) => {
      const since = "2026-11-21T08:49:00Z";
      vi.stubGlobal(
        "fetch",
        vi.fn(async () =>
          Response.json({ ...metadata, status, waiting_for: waiting, waiting_since: since }),
        ),
      );
      renderPage();
      await screen.findByText(`Waiting for ${service}`);
      const time = new Date(since).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
      expect(
        screen.getByText(
          new RegExp(
            `Waiting for ${service} since ${time.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\. The job fails if it can't start within an hour\\.`,
          ),
        ),
      ).toBeDefined();
    },
  );

  it("says nothing about waiting when the job is not waiting", async () => {
    stubJob("queued");
    renderPage();
    await screen.findByRole("status");
    expect(screen.queryByText(/Waiting for/)).toBeNull();
  });

  it("asks for the stored record with detail=full", async () => {
    // Without detail=full the API answers only the job ID and the status.
    const fetchMock = vi.fn<typeof fetch>(async (path) =>
      Response.json(
        path === "/api/jobs/abc?detail=full"
          ? { ...metadata, status: "queued" }
          : { job_id: "abc", status: "queued" },
      ),
    );
    vi.stubGlobal("fetch", fetchMock);
    renderPage();
    await screen.findByRole("heading", { name: "study.pdf" });
    expect(fetchMock.mock.calls.map(([path]) => path)).toEqual(["/api/jobs/abc?detail=full"]);
  });

  it("handles an unnamed PDF that failed while extracting", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        Response.json({
          ...metadata,
          display_name: null,
          status: "failed",
          failed_stage: "extracting",
          error: { code: "timeout" },
        }),
      ),
    );
    renderPage();
    expect(await screen.findByText("Failed while extracting")).toBeDefined();
    expect(screen.getByText("Stopped at step 4 of 5, Extracting.")).toBeDefined();
    expect(screen.getByRole("heading", { level: 2, name: "Job" })).toBeDefined();
  });

  it("loads the next job and cancels an outstanding request when navigating", async () => {
    let firstSignal: AbortSignal | null | undefined;
    const fetchMock = vi.fn<typeof fetch>(async (path, init) => {
      if (path === "/api/jobs/abc?detail=full") {
        firstSignal = init?.signal;
        return new Promise<Response>((_resolve, reject) => {
          init?.signal?.addEventListener("abort", () =>
            reject(new DOMException("Aborted", "AbortError")),
          );
        });
      }
      return answer(path, {
        ...metadata,
        job_id: "second",
        display_name: "second.pdf",
        status: "done",
      });
    });
    vi.stubGlobal("fetch", fetchMock);
    const router = renderPage();
    await act(() => router.navigate("/jobs/second"));
    await screen.findByRole("heading", { name: "second.pdf" });
    expect(firstSignal?.aborted).toBe(true);
    expect(screen.getByText("second")).toBeDefined();
    expect(screen.queryByText("abc")).toBeNull();
  });

  it("does not start a request while the tab is initially hidden", async () => {
    vi.useFakeTimers();
    vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    const fetchMock = stubJob("queued");
    renderPage();
    await tick(6000);
    expect(fetchMock).not.toHaveBeenCalled();
    vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await tick();
    expect(screen.getByRole("status").textContent).toBe("Queued");
  });

  it.each([
    [
      "invalid_pdf",
      "parsing",
      "The file could not be read as a valid PDF.",
      "Failed while parsing",
      "Stopped at step 2 of 5, Parsing.",
    ],
    [
      "parse_failed",
      "parsing",
      "The PDF could not be parsed.",
      "Failed while parsing",
      "Stopped at step 2 of 5, Parsing.",
    ],
    [
      "extraction_failed",
      "extracting",
      "Traits could not be extracted from the parsed document.",
      "Failed while extracting",
      "Stopped at step 4 of 5, Extracting.",
    ],
    [
      "timeout",
      "parsing",
      "The job took too long while the PDF was being parsed.",
      "Failed while parsing",
      "Stopped at step 2 of 5, Parsing.",
    ],
    [
      "internal_error",
      "queued",
      "An unexpected error stopped the job while the job was queued.",
      "Failed in the queue",
      "Stopped at step 1 of 5, Queued.",
    ],
    [
      "retries_exhausted",
      "extracting",
      "The job was tried until its attempt limit while traits were being extracted.",
      "Failed while extracting",
      "Stopped at step 4 of 5, Extracting.",
    ],
    [
      "deferral_expired",
      "queued",
      "A service the job needs did not answer for an hour while the job was queued.",
      "Failed in the queue",
      "Stopped at step 1 of 5, Queued.",
    ],
    [
      "deferral_expired",
      "parsing",
      "A service the job needs did not answer for an hour while the PDF was being parsed.",
      "Failed while parsing",
      "Stopped at step 2 of 5, Parsing.",
    ],
    [
      "deferral_expired",
      "parsed",
      "A service the job needs did not answer for an hour while the job was waiting to be extracted.",
      "Failed before extracting",
      "Stopped at step 3 of 5, Parsed.",
    ],
    [
      "deferral_expired",
      "extracting",
      "A service the job needs did not answer for an hour while traits were being extracted.",
      "Failed while extracting",
      "Stopped at step 4 of 5, Extracting.",
    ],
  ] as const)("explains $code at $stage", async (code, stage, message, chip, caption) => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        Response.json({
          ...metadata,
          status: "failed",
          failed_stage: stage,
          error: { code },
        }),
      ),
    );
    renderPage();
    expect(await screen.findByText(chip)).toBeDefined();
    const alert = screen.getByRole("alert");
    expect(alert.textContent).toContain(code);
    expect(alert.textContent).toContain(message);
    expect(screen.getByText(caption)).toBeDefined();
  });

  it.each([404, 422])("stops polling and explains an unknown job on %s", async (status) => {
    vi.useFakeTimers();
    const fetchMock = vi.fn(async () => new Response(null, { status }));
    vi.stubGlobal("fetch", fetchMock);
    renderPage();
    await tick();
    expect(screen.getByRole("alert").textContent).toBe("There is no such job.");
    await tick(12000);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it.each(["done", "failed"] as const)("polls until %s and then stops", async (status) => {
    vi.useFakeTimers();
    let response: Record<string, unknown> = {
      ...metadata,
      status: "queued",
      error: { code: "parse_failed" },
    };
    const fetchMock = vi.fn(async (path: RequestInfo | URL) => answer(path, response));
    vi.stubGlobal("fetch", fetchMock);
    renderPage();
    await tick();
    response =
      status === "failed"
        ? { ...response, status, failed_stage: "parsing" }
        : { ...response, status };
    await tick(3000);
    expect(
      screen.getByText(status === "done" ? "Done" : "Failed while parsing").getAttribute("role"),
    ).toBe("status");
    const calls = fetchMock.mock.calls.length;
    await tick(12000);
    expect(fetchMock.mock.calls.length).toBe(calls);
  });

  it("pauses in a hidden tab and resumes when visible", async () => {
    vi.useFakeTimers();
    const fetchMock = stubJob("queued");
    renderPage();
    await tick();
    vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    const calls = fetchMock.mock.calls.length;
    await tick(12000);
    expect(fetchMock.mock.calls.length).toBe(calls);
    vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await tick(3000);
    expect(fetchMock.mock.calls.length).toBeGreaterThan(calls);
  });

  it.each([false, true])("retries a 503 and recovers (cached job: %s)", async (cached) => {
    vi.useFakeTimers();
    let unavailable = !cached;
    const fetchMock = vi.fn(async () =>
      unavailable
        ? new Response(null, { status: 503 })
        : Response.json({ ...metadata, status: "queued" }),
    );
    vi.stubGlobal("fetch", fetchMock);
    renderPage();
    await tick();
    if (cached) {
      unavailable = true;
      await tick(3000);
      expect(screen.getByText("study.pdf")).toBeDefined();
    }
    expect(
      screen.getAllByRole("alert").some((el) => el.textContent?.includes("Retrying automatically")),
    ).toBe(true);
    unavailable = false;
    await tick(3000);
    expect(
      screen
        .queryAllByRole("alert")
        .some((el) => el.textContent?.includes("Retrying automatically")),
    ).toBe(false);
    expect(screen.getByRole("status").textContent).toBe("Queued");
  });
});
