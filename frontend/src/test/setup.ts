import { vi } from "vitest";

// Keep pdf.js out of jsdom unit tests. Files that care stub openPdf locally.
vi.mock("../pdf/pdfjs", () => ({
  openPdf: vi.fn(),
}));

// jsdom has no matchMedia. JobDetailPage and others subscribe via useSyncExternalStore.
Object.defineProperty(window, "matchMedia", {
  writable: true,
  configurable: true,
  value: (query: string): MediaQueryList => {
    const listeners = new Set<(event: MediaQueryListEvent) => void>();
    return {
      matches: false,
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: (type: string, listener: EventListenerOrEventListenerObject | null) => {
        if (type === "change" && typeof listener === "function") {
          listeners.add(listener as (event: MediaQueryListEvent) => void);
        }
      },
      removeEventListener: (type: string, listener: EventListenerOrEventListenerObject | null) => {
        if (type === "change" && typeof listener === "function") {
          listeners.delete(listener as (event: MediaQueryListEvent) => void);
        }
      },
      dispatchEvent: () => true,
    };
  },
});

window.scrollTo = vi.fn();
