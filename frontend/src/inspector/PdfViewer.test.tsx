import { cleanup, render, screen, waitFor } from "@testing-library/react";
import type { PDFDocumentProxy } from "pdfjs-dist";
import { afterEach, describe, expect, it, vi } from "vitest";
import { PdfViewer } from "./PdfViewer";

afterEach(cleanup);

function pdfDouble(renderPage: ReturnType<typeof vi.fn>): PDFDocumentProxy {
  return {
    numPages: 3,
    getPage: vi.fn(async () => ({
      getViewport: ({ scale }: { scale: number }) => ({ width: 100 * scale, height: 200 * scale }),
      render: renderPage,
    })),
  } as unknown as PDFDocumentProxy;
}

describe("PdfViewer", () => {
  it("shows the page number and cancels a render when it unmounts", async () => {
    class ResizeObserverStub {
      observe() {}
      unobserve() {}
      disconnect() {}
    }
    window.ResizeObserver = ResizeObserverStub as unknown as typeof ResizeObserver;
    const cancel = vi.fn();
    const renderPage = vi.fn(() => ({ promise: Promise.resolve(), cancel }));
    const pdf = pdfDouble(renderPage);
    const view = render(<PdfViewer pdf={pdf} page={2} onPage={() => {}} />);
    expect((screen.getByLabelText("Page number") as HTMLInputElement).value).toBe("2");
    await waitFor(() => expect(renderPage).toHaveBeenCalled());
    view.unmount();
    expect(cancel).toHaveBeenCalled();
  });

  it("does not surface an unhandled rejection when a page is missing", async () => {
    class ResizeObserverStub {
      observe() {}
      unobserve() {}
      disconnect() {}
    }
    window.ResizeObserver = ResizeObserverStub as unknown as typeof ResizeObserver;
    const rejections: unknown[] = [];
    const onRejection = (event: PromiseRejectionEvent) => {
      rejections.push(event.reason);
    };
    window.addEventListener("unhandledrejection", onRejection);
    const cancel = vi.fn();
    const renderPage = vi.fn(() => ({ promise: Promise.resolve(), cancel }));
    const pdf = {
      numPages: 2,
      getPage: vi.fn(async (pageNumber: number) => {
        if (pageNumber > 2) {
          throw new Error("missing page");
        }
        return {
          getViewport: ({ scale }: { scale: number }) => ({
            width: 100 * scale,
            height: 200 * scale,
          }),
          render: renderPage,
        };
      }),
    } as unknown as PDFDocumentProxy;
    render(<PdfViewer pdf={pdf} page={3} onPage={() => {}} />);
    await waitFor(() => expect(pdf.getPage).toHaveBeenCalled());
    expect(await screen.findByRole("alert")).toBeDefined();
    await new Promise((resolve) => setTimeout(resolve, 50));
    window.removeEventListener("unhandledrejection", onRejection);
    expect(rejections).toEqual([]);
  });
});
