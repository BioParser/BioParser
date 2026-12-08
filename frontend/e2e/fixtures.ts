import { test as base, expect } from "@playwright/test";

export const test = base;

test.beforeEach(async ({ request }) => {
  const reset = await request.post("/_mock/reset");
  if (!reset.ok()) {
    throw new Error(`mock reset failed with status ${reset.status()}`);
  }
});

export { expect };
