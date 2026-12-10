import { renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { usePageHideFlush } from "./usePageHideFlush";

describe("usePageHideFlush", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("calls flush on pagehide while enabled", () => {
    const flush = vi.fn();
    renderHook(({ enabled }) => usePageHideFlush(enabled, flush), {
      initialProps: { enabled: true },
    });
    window.dispatchEvent(new PageTransitionEvent("pagehide"));
    expect(flush).toHaveBeenCalledTimes(1);
  });

  it("does not listen when disabled", () => {
    const flush = vi.fn();
    const addSpy = vi.spyOn(window, "addEventListener");
    renderHook(() => usePageHideFlush(false, flush));
    expect(addSpy.mock.calls.some(([event]) => event === "pagehide")).toBe(false);
    window.dispatchEvent(new PageTransitionEvent("pagehide"));
    expect(flush).not.toHaveBeenCalled();
  });
});
