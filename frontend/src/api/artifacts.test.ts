import { describe, expect, it } from "vitest";
import { retryArtifact } from "./artifacts";
import { ApiError } from "./client";

describe("retryArtifact", () => {
  it("retries a storage outage", () => {
    expect(retryArtifact(0, new ApiError(503, "storage_unavailable", "down"))).toBe(true);
  });

  it("does not retry a missing artifact", () => {
    expect(retryArtifact(0, new ApiError(409, "artifact_not_available", "not yet"))).toBe(false);
  });

  it("does not retry an unreadable artifact", () => {
    expect(retryArtifact(0, new ApiError(500, "artifact_invalid", "broken"))).toBe(false);
  });
});
