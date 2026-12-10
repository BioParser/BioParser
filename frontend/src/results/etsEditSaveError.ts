import { ApiError } from "../api/client";

export function etsEditSaveErrorMessage(error: Error): string {
  if (error instanceof ApiError && error.status === 422) {
    return "Those edits are not allowed. Check the values and try again.";
  }
  return "The edits could not be saved. Try again.";
}
