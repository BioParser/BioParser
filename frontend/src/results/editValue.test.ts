import { describe, expect, it } from "vitest";
import { editValueTooLong, MAX_EDIT_VALUE_LENGTH, sanitizeEditValue } from "./editValue";

describe("sanitizeEditValue", () => {
  it("strips control characters and collapses line breaks", () => {
    expect(sanitizeEditValue("a\u0007.5")).toBe("a.5");
    expect(sanitizeEditValue("line 1\nline 2")).toBe("line 1 | line 2");
    expect(sanitizeEditValue("a\nb\nc\nd")).toBe("a | b | c | d");
    expect(sanitizeEditValue("abc\n")).toBe("abc");
    expect(sanitizeEditValue("\n")).toBe("");
    expect(sanitizeEditValue("\u2028")).toBe("");
    expect(sanitizeEditValue("  spaced  ")).toBe("spaced");
    expect(sanitizeEditValue("a   b\t\tc   d")).toBe("a b c d");
  });

  it("flags values over the shared max length", () => {
    const max = "x".repeat(MAX_EDIT_VALUE_LENGTH);
    expect(editValueTooLong(max)).toBe(false);
    expect(editValueTooLong(`${max}x`)).toBe(true);
  });
});
