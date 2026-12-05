import type { Page } from "@playwright/test";

// Preview does not inject a key. Specs that need the UI set one for the tab.
export async function withApiKey(page: Page) {
  await page.addInitScript(() => sessionStorage.setItem("bioparser.apiKey", "test-key"));
}
