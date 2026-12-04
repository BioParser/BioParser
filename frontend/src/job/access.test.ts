import { describe, expect, it } from "vitest";
import type { JobStatusFullResponse } from "../api/client";
import { inspectorAccess } from "./access";

function job(patch: Record<string, unknown>): JobStatusFullResponse {
  return patch as JobStatusFullResponse;
}

describe("inspectorAccess", () => {
  it("is none until a job is known", () => {
    expect(inspectorAccess(undefined)).toBe("none");
  });

  it("is none while the PDF is still being parsed", () => {
    expect(inspectorAccess(job({ status: "queued" }))).toBe("none");
    expect(inspectorAccess(job({ status: "parsing" }))).toBe("none");
  });

  it("is parse once the pages are stored and the traits are not", () => {
    expect(inspectorAccess(job({ status: "parsed" }))).toBe("parse");
    expect(inspectorAccess(job({ status: "extracting" }))).toBe("parse");
  });

  it("is full when the job is done", () => {
    expect(inspectorAccess(job({ status: "done" }))).toBe("full");
  });

  it("keeps parse for a failure that happened after the parse was stored", () => {
    expect(inspectorAccess(job({ status: "failed", failed_stage: "parsed" }))).toBe("parse");
    expect(inspectorAccess(job({ status: "failed", failed_stage: "extracting" }))).toBe("parse");
    expect(inspectorAccess(job({ status: "failed", failed_stage: "parsing" }))).toBe("none");
    expect(inspectorAccess(job({ status: "failed", failed_stage: "queued" }))).toBe("none");
  });

  it("keeps parse for a cancel that happened after the parse was stored", () => {
    expect(inspectorAccess(job({ status: "cancelled", cancelled_stage: "parsed" }))).toBe("parse");
    expect(inspectorAccess(job({ status: "cancelled", cancelled_stage: "extracting" }))).toBe(
      "parse",
    );
    expect(inspectorAccess(job({ status: "cancelled", cancelled_stage: "parsing" }))).toBe("none");
    expect(inspectorAccess(job({ status: "cancelled", cancelled_stage: "queued" }))).toBe("none");
  });
});
