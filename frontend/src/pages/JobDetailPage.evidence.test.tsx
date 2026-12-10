import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, describe, expect, it, type Mock, vi } from "vitest";
import { clearApiKey, setApiKey } from "../api/apiKey";
import { routes } from "../routes";

// Vitest globals are off, so Testing Library cannot register its cleanup by itself.
afterEach(cleanup);

let fetchMock: Mock<typeof fetch>;

const JOB = {
  job_id: "job-1",
  status: "done",
  display_name: "study.pdf",
  parser: "mineru",
  extractor: "default",
  created_at: "2026-11-10T10:00:00Z",
  document_checksum: "a".repeat(64),
  waiting_for: null,
  waiting_since: null,
};

beforeEach(() => {
  setApiKey("test-key", false);
  fetchMock = vi.fn<typeof fetch>(async (input) => {
    const path = String(input);
    if (path.endsWith("/ets")) return Response.json({ rows: [] });
    if (path.includes("/artifacts/")) {
      return Response.json(
        { detail: { code: "artifact_not_available", message: "x" } },
        { status: 409 },
      );
    }
    return Response.json(JOB);
  });
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
  clearApiKey("forgotten");
  sessionStorage.clear();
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

function renderAt(path: string): ReturnType<typeof createMemoryRouter> {
  stubLayout();
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return router;
}

describe("JobDetailPage evidence", () => {
  it("keeps the inspector closed for ?observation", async () => {
    renderAt("/jobs/job-1?observation=0");
    await screen.findByRole("heading", { name: "study.pdf" });
    expect(screen.queryByRole("region", { name: "Inspector" })).toBeNull();
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes("/artifacts/"))).toBe(false);
  });

  it("loads no artifacts without an observation or an open pane", async () => {
    renderAt("/jobs/job-1");
    await screen.findByRole("heading", { name: "Job" });
    expect(screen.queryByRole("region", { name: "Inspector" })).toBeNull();
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes("/artifacts/"))).toBe(false);
  });

  it("ignores an observation that is not a number", async () => {
    renderAt("/jobs/job-1?observation=abc");
    await screen.findByRole("heading", { name: "Job" });
    expect(screen.queryByRole("region", { name: "Inspector" })).toBeNull();
  });

  it("opens the inspector only from its button", async () => {
    const router = renderAt("/jobs/job-1?observation=0");
    await screen.findByRole("heading", { name: "study.pdf" });
    fireEvent.click(screen.getByRole("button", { name: "Inspector" }));
    expect(await screen.findByRole("region", { name: "Inspector" })).toBeDefined();
    expect(router.state.location.search).toContain("inspect=1");
    expect(router.state.location.search).toContain("pane=evidence");
    expect(fetchMock).toHaveBeenCalledWith("/api/jobs/job-1/artifacts/parser", expect.anything());
  });

  it("closes the inspector from its close button", async () => {
    const router = renderAt("/jobs/job-1?inspect=1&pane=parse&observation=0");
    await screen.findByRole("region", { name: "Inspector" });
    fireEvent.click(screen.getByRole("button", { name: "Close inspector" }));
    expect(screen.queryByRole("region", { name: "Inspector" })).toBeNull();
    expect(router.state.location.search).toBe("?pane=parse&observation=0");
  });
});
