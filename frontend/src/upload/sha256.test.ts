import { afterEach, describe, expect, it, vi } from "vitest";
import { sha256Hex } from "./sha256";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("sha256Hex", () => {
  it("gives the lowercase hex digest the API stores a PDF under", async () => {
    // printf '%PDF-1.7\n' | sha256sum
    expect(await sha256Hex(new File(["%PDF-1.7\n"], "a.pdf"))).toBe(
      "0716f9264c9fe19f5d7455276107f3ddcc1d3497f63d60689a73558ae8a1bf5e",
    );
  });

  it("is null when the browser cannot hash", async () => {
    vi.stubGlobal("crypto", {});
    expect(await sha256Hex(new File(["%PDF-1.7\n"], "a.pdf"))).toBeNull();
  });
});
