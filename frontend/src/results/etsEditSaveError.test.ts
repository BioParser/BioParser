import { describe, expect, it } from "vitest";
import { ApiError } from "../api/client";
import { etsEditSaveErrorMessage } from "./etsEditSaveError";

describe("etsEditSaveErrorMessage", () => {
  it("explains validation failures", () => {
    const error = new ApiError(422, "invalid_ets_edit", "bad");
    expect(etsEditSaveErrorMessage(error)).toContain("not allowed");
  });

  it("explains other failures", () => {
    expect(etsEditSaveErrorMessage(new Error("network"))).toContain("could not be saved");
  });
});
