import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { JobStatusFullResponse } from "../api/client";
import { Inspector } from "./Inspector";

const openPdf = vi.hoisted(() => vi.fn());
vi.mock("../pdf/pdfjs", () => ({ openPdf }));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function isMergedEtsRequest(path: string): boolean {
  return path.includes("/ets") && !path.includes("/edits");
}

function mergedEtsJson(rowCount: number, warnings = "") {
  const rows = Array.from({ length: rowCount }, (_, index) => ({
    verbatimTraitName: "mass",
    verbatimTraitValue: "12",
    measurementID: String(index + 1),
    warnings,
  }));
  return { bibliographicCitation: "", author: "", rows };
}

function RemountInspector({ job }: { job: JobStatusFullResponse }) {
  const [open, setOpen] = useState(true);
  const [page, setPage] = useState<number | null>(null);
  const [fieldFocus, setFieldFocus] = useState<{ field: string; tick: number } | null>({
    field: "verbatimTraitName",
    tick: 1,
  });
  const onPage = vi.fn((next: number) => setPage(next));
  return (
    <>
      <button
        type="button"
        onClick={() => {
          setOpen((current) => {
            if (current) {
              setFieldFocus(null);
            }
            return !current;
          });
        }}
      >
        Toggle inspector
      </button>
      {open ? (
        <Inspector
          key="open"
          jobId="job-1"
          job={job}
          mode="evidence"
          onMode={() => {}}
          observationIndex={0}
          page={page}
          onPage={onPage}
          onCollapse={() => setFieldFocus(null)}
          focusField={fieldFocus}
        />
      ) : null}
    </>
  );
}

function ReselectRow({ job }: { job: JobStatusFullResponse }) {
  const [observation, setObservation] = useState<number | null>(0);
  const [page, setPage] = useState<number | null>(null);
  const onPage = vi.fn((next: number) => setPage(next));
  return (
    <>
      <button type="button" onClick={() => setObservation(null)}>
        Clear row
      </button>
      <button type="button" onClick={() => setObservation(0)}>
        Select row
      </button>
      <Inspector
        jobId="job-1"
        job={job}
        mode="evidence"
        onMode={() => {}}
        observationIndex={observation}
        page={page}
        onPage={onPage}
        onCollapse={() => {}}
      />
    </>
  );
}

function ChangingPage({ job }: { job: JobStatusFullResponse }) {
  const [page, setPage] = useState<number | null>(null);
  const [observation, setObservation] = useState(0);
  // A new function each render, as useSearchParams does when the page changes.
  const onPage = (next: number) => setPage(next);
  return (
    <>
      <button type="button" onClick={() => setObservation((current) => (current === 0 ? 1 : 0))}>
        Other observation
      </button>
      <Inspector
        jobId="job-1"
        job={job}
        mode="evidence"
        onMode={() => {}}
        observationIndex={observation}
        page={page}
        onPage={onPage}
        onCollapse={() => {}}
        focusField={{ field: "verbatimTraitName", tick: 1 }}
      />
    </>
  );
}

function renderInspector() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <Inspector
        jobId="abc"
        job={undefined}
        mode="parse"
        onMode={() => {}}
        observationIndex={null}
        page={null}
        onPage={() => {}}
        onCollapse={() => {}}
        evidenceReady={false}
      />
    </QueryClientProvider>,
  );
}

describe("Inspector", () => {
  it("says the PDF is not parsed yet when the parser artifact is not ready", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(JSON.stringify({ detail: { code: "artifact_not_ready", message: "no" } }), {
            status: 409,
            headers: { "content-type": "application/json" },
          }),
      ),
    );
    renderInspector();
    expect(await screen.findByText("This PDF is not parsed yet.")).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Evidence" }).hasAttribute("disabled")).toBe(true);
    expect(screen.getByRole("tab", { name: "Parse" }).getAttribute("aria-selected")).toBe("true");
  });

  it("stays on a cited page after a results field opened a different one", async () => {
    openPdf.mockResolvedValue({
      numPages: 2,
      getPage: async () => ({
        getViewport: () => ({ width: 100, height: 200 }),
        render: () => ({ promise: Promise.resolve(), cancel: () => {} }),
      }),
      loadingTask: { destroy: () => {} },
    });
    window.ResizeObserver = class {
      observe() {}
      unobserve() {}
      disconnect() {}
    } as unknown as typeof ResizeObserver;
    const checksum = "a".repeat(64);
    const block = (id: string, text: string) => ({
      block_id: id,
      order: 0,
      kind: "text",
      role: "body",
      bbox: { x0: 0.1, y0: 0.2, x1: 0.4, y1: 0.3 },
      content: { type: "text", text },
    });
    const job = {
      job_id: "job-1",
      status: "done",
      display_name: "study.pdf",
      parser: "mineru",
      extractor: "default",
      created_at: "2026-11-10T10:00:00Z",
      document_checksum: checksum,
      waiting_for: null,
      waiting_since: null,
    } as JobStatusFullResponse;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const path = String(input);
        if (path.endsWith("/artifacts/parser")) {
          return Response.json({
            schema_version: "2",
            pages: [
              { page_number: 1, width: 100, height: 200, blocks: [block("name", "mass")] },
              {
                page_number: 2,
                width: 100,
                height: 200,
                blocks: [block("value", "12"), block("name2", "leaf")],
              },
            ],
          });
        }
        if (path.endsWith("/artifacts/extraction")) {
          return Response.json({
            observations: [
              {
                verbatimTraitName: {
                  kind: "citation",
                  text: "mass",
                  evidence: [{ block_id: "name", start: 0, end: 4 }],
                },
                verbatimTraitValue: {
                  kind: "citation",
                  text: "12",
                  evidence: [{ block_id: "value", start: 0, end: 2 }],
                },
              },
              {
                verbatimTraitName: {
                  kind: "citation",
                  text: "leaf",
                  evidence: [{ block_id: "name2", start: 0, end: 4 }],
                },
                verbatimTraitValue: {
                  kind: "citation",
                  text: "12",
                  evidence: [{ block_id: "value", start: 0, end: 2 }],
                },
              },
            ],
          });
        }
        if (isMergedEtsRequest(path)) {
          return Response.json(mergedEtsJson(2));
        }
        if (path.endsWith("/file")) return new Response(new Uint8Array([37, 80, 68, 70]));
        return Response.json(job);
      }),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <ChangingPage job={job} />
      </QueryClientProvider>,
    );
    await screen.findByRole("button", { name: /Verbatim trait name/ });
    await waitFor(() => {
      expect((screen.getByRole("textbox", { name: "Page number" }) as HTMLInputElement).value).toBe(
        "1",
      );
    });
    fireEvent.click(screen.getByRole("button", { name: "2" }));
    expect((screen.getByRole("textbox", { name: "Page number" }) as HTMLInputElement).value).toBe(
      "2",
    );
    fireEvent.click(screen.getByRole("button", { name: /Verbatim trait value/ }));
    expect(
      screen.getByRole("button", { name: /Verbatim trait value/ }).getAttribute("aria-pressed"),
    ).toBe("true");
    expect((screen.getByRole("textbox", { name: "Page number" }) as HTMLInputElement).value).toBe(
      "2",
    );
    fireEvent.click(screen.getByRole("button", { name: /Verbatim trait value/ }));
    expect(
      screen.getByRole("button", { name: /Verbatim trait value/ }).getAttribute("aria-pressed"),
    ).toBe("false");
    fireEvent.click(screen.getByRole("button", { name: /Verbatim trait name/ }));
    expect((screen.getByRole("textbox", { name: "Page number" }) as HTMLInputElement).value).toBe(
      "1",
    );
    fireEvent.click(screen.getByRole("button", { name: "Other observation" }));
    await waitFor(() => {
      expect((screen.getByRole("textbox", { name: "Page number" }) as HTMLInputElement).value).toBe(
        "2",
      );
    });
    expect(
      screen.getByRole("button", { name: /Verbatim trait name/ }).getAttribute("aria-pressed"),
    ).toBe("true");
    fireEvent.click(screen.getByRole("button", { name: /Verbatim trait name/ }));
    fireEvent.click(screen.getByRole("button", { name: "Other observation" }));
    expect(
      screen.getByRole("button", { name: /Verbatim trait value/ }).getAttribute("aria-pressed"),
    ).toBe("false");
  });

  it("does not replay a results field click when the inspector remounts", async () => {
    openPdf.mockResolvedValue({
      numPages: 2,
      getPage: async () => ({
        getViewport: () => ({ width: 100, height: 200 }),
        render: () => ({ promise: Promise.resolve(), cancel: () => {} }),
      }),
      loadingTask: { destroy: () => {} },
    });
    window.ResizeObserver = class {
      observe() {}
      unobserve() {}
      disconnect() {}
    } as unknown as typeof ResizeObserver;
    const checksum = "a".repeat(64);
    const block = (id: string, text: string) => ({
      block_id: id,
      order: 0,
      kind: "text",
      role: "body",
      bbox: { x0: 0.1, y0: 0.2, x1: 0.4, y1: 0.3 },
      content: { type: "text", text },
    });
    const job = {
      job_id: "job-1",
      status: "done",
      display_name: "study.pdf",
      parser: "mineru",
      extractor: "default",
      created_at: "2026-11-10T10:00:00Z",
      document_checksum: checksum,
      waiting_for: null,
      waiting_since: null,
    } as JobStatusFullResponse;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const path = String(input);
        if (path.endsWith("/artifacts/parser")) {
          return Response.json({
            schema_version: "2",
            pages: [
              { page_number: 1, width: 100, height: 200, blocks: [block("name", "mass")] },
              { page_number: 2, width: 100, height: 200, blocks: [] },
            ],
          });
        }
        if (path.endsWith("/artifacts/extraction")) {
          return Response.json({
            observations: [
              {
                verbatimTraitName: {
                  kind: "citation",
                  text: "mass",
                  evidence: [{ block_id: "name", start: 0, end: 4 }],
                },
                verbatimTraitValue: {
                  kind: "citation",
                  text: "12",
                  evidence: [{ block_id: "value", start: 0, end: 2 }],
                },
              },
            ],
          });
        }
        if (isMergedEtsRequest(path)) {
          return Response.json(mergedEtsJson(1));
        }
        if (path.endsWith("/file")) return new Response(new Uint8Array([37, 80, 68, 70]));
        return Response.json(job);
      }),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <RemountInspector job={job} />
      </QueryClientProvider>,
    );
    await screen.findByRole("button", { name: /Verbatim trait name/ });
    await waitFor(() => {
      expect((screen.getByRole("textbox", { name: "Page number" }) as HTMLInputElement).value).toBe(
        "1",
      );
    });
    const toggle = screen.getByRole("button", { name: "Toggle inspector" });
    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    await waitFor(() => {
      expect((screen.getByRole("textbox", { name: "Page number" }) as HTMLInputElement).value).toBe(
        "2",
      );
    });
    fireEvent.click(toggle);
    fireEvent.click(toggle);
    await screen.findByRole("button", { name: /Verbatim trait name/ });
    expect((screen.getByRole("textbox", { name: "Page number" }) as HTMLInputElement).value).toBe(
      "2",
    );
  });

  it("recentres a row after the selection was cleared and chosen again", async () => {
    openPdf.mockResolvedValue({
      numPages: 2,
      getPage: async () => ({
        getViewport: () => ({ width: 100, height: 200 }),
        render: () => ({ promise: Promise.resolve(), cancel: () => {} }),
      }),
      loadingTask: { destroy: () => {} },
    });
    window.ResizeObserver = class {
      observe() {}
      unobserve() {}
      disconnect() {}
    } as unknown as typeof ResizeObserver;
    const checksum = "a".repeat(64);
    const block = (id: string, text: string) => ({
      block_id: id,
      order: 0,
      kind: "text",
      role: "body",
      bbox: { x0: 0.1, y0: 0.2, x1: 0.4, y1: 0.3 },
      content: { type: "text", text },
    });
    const job = {
      job_id: "job-1",
      status: "done",
      display_name: "study.pdf",
      parser: "mineru",
      extractor: "default",
      created_at: "2026-11-10T10:00:00Z",
      document_checksum: checksum,
      waiting_for: null,
      waiting_since: null,
    } as JobStatusFullResponse;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const path = String(input);
        if (path.endsWith("/artifacts/parser")) {
          return Response.json({
            schema_version: "2",
            pages: [
              { page_number: 1, width: 100, height: 200, blocks: [block("name", "mass")] },
              { page_number: 2, width: 100, height: 200, blocks: [block("value", "12")] },
            ],
          });
        }
        if (path.endsWith("/artifacts/extraction")) {
          return Response.json({
            observations: [
              {
                verbatimTraitName: {
                  kind: "citation",
                  text: "mass",
                  evidence: [{ block_id: "name", start: 0, end: 4 }],
                },
                verbatimTraitValue: {
                  kind: "citation",
                  text: "12",
                  evidence: [{ block_id: "value", start: 0, end: 2 }],
                },
              },
            ],
          });
        }
        if (isMergedEtsRequest(path)) {
          return Response.json(mergedEtsJson(1));
        }
        if (path.endsWith("/file")) return new Response(new Uint8Array([37, 80, 68, 70]));
        return Response.json(job);
      }),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <ReselectRow job={job} />
      </QueryClientProvider>,
    );
    await screen.findByRole("button", { name: /Verbatim trait name/ });
    fireEvent.click(screen.getByRole("button", { name: "2" }));
    await waitFor(() => {
      expect((screen.getByRole("textbox", { name: "Page number" }) as HTMLInputElement).value).toBe(
        "2",
      );
    });
    fireEvent.click(screen.getByRole("button", { name: "Clear row" }));
    fireEvent.click(screen.getByRole("button", { name: "Select row" }));
    await waitFor(() => {
      expect((screen.getByRole("textbox", { name: "Page number" }) as HTMLInputElement).value).toBe(
        "2",
      );
    });
  });

  it("shows a notice when merged ETS rows have hand-edited cells", async () => {
    openPdf.mockResolvedValue({
      numPages: 1,
      getPage: async () => ({
        getViewport: () => ({ width: 100, height: 200 }),
        render: () => ({ promise: Promise.resolve(), cancel: () => {} }),
      }),
      loadingTask: { destroy: () => {} },
    });
    window.ResizeObserver = class {
      observe() {}
      unobserve() {}
      disconnect() {}
    } as unknown as typeof ResizeObserver;
    const checksum = "a".repeat(64);
    const block = (id: string, text: string) => ({
      block_id: id,
      order: 0,
      kind: "text",
      role: "body",
      bbox: { x0: 0.1, y0: 0.2, x1: 0.4, y1: 0.3 },
      content: { type: "text", text },
    });
    const job = {
      job_id: "job-1",
      status: "done",
      display_name: "study.pdf",
      parser: "mineru",
      extractor: "default",
      created_at: "2026-11-10T10:00:00Z",
      document_checksum: checksum,
      waiting_for: null,
      waiting_since: null,
    } as JobStatusFullResponse;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const path = String(input);
        if (path.endsWith("/artifacts/parser")) {
          return Response.json({
            schema_version: "2",
            pages: [{ page_number: 1, width: 100, height: 200, blocks: [block("name", "mass")] }],
          });
        }
        if (path.endsWith("/artifacts/extraction")) {
          return Response.json({
            observations: [
              {
                verbatimTraitName: {
                  kind: "citation",
                  text: "mass",
                  evidence: [{ block_id: "name", start: 0, end: 4 }],
                },
                verbatimTraitValue: {
                  kind: "citation",
                  text: "12",
                  evidence: [{ block_id: "name", start: 5, end: 7 }],
                },
              },
            ],
          });
        }
        if (isMergedEtsRequest(path)) {
          return Response.json(mergedEtsJson(1, "hand_edited:verbatimTraitValue"));
        }
        if (path.endsWith("/file")) return new Response(new Uint8Array([37, 80, 68, 70]));
        return Response.json(job);
      }),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <Inspector
          jobId="job-1"
          job={job}
          mode="evidence"
          onMode={() => {}}
          observationIndex={0}
          page={1}
          onPage={() => {}}
          onCollapse={() => {}}
        />
      </QueryClientProvider>,
    );
    expect(await screen.findByText(/edited by hand/i)).toBeTruthy();
    expect(
      screen.getByText(/evidence below is still the extracted text/i),
    ).toBeTruthy();
  });
});
