import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Inspector } from "./Inspector";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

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
});
