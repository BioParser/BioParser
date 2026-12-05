import { expect, test } from "@playwright/test";
import { IDS } from "../mock/ids.ts";
import { withApiKey } from "./apiKey.ts";

// On a wide screen the inspector opens beside the results table. Selecting a row must leave
// that row where it is in the left pane: a long table puts the row far below the top.
test.use({ viewport: { width: 1280, height: 800 } });

test("selecting a row keeps it where it is in the pane", async ({ page }) => {
  await withApiKey(page);
  await page.goto(`/ui/jobs/${IDS.doneTables}?inspect=1&pane=evidence`);
  const rows = page.getByRole("region", { name: "Observations" });
  await expect(rows).toBeVisible();
  await expect(page.getByRole("region", { name: "Inspector" })).toBeVisible();

  const left = page.locator(".insp-left");
  const numbers = await page.locator(".results-open").allTextContents();
  const targets = numbers.slice(-2);
  for (const number of targets) {
    const row = page
      .locator("tbody tr")
      .filter({ has: page.locator(".results-open", { hasText: new RegExp(`^${number}$`) }) })
      .first();
    await row.scrollIntoViewIfNeeded();
    expect(
      await left.evaluate((el) => el.scrollTop),
      "the row is far down the pane",
    ).toBeGreaterThan(100);
    const beforeY = (await row.boundingBox())?.y ?? 0;
    const beforeScroll = await left.evaluate((el) => el.scrollTop);
    await row.click();
    await expect(row).toHaveAttribute("aria-current", "true");
    await expect(page.getByRole("tab", { name: "Evidence" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    const afterY = (await row.boundingBox())?.y ?? 0;
    const afterScroll = await left.evaluate((el) => el.scrollTop);
    expect(Math.abs(afterY - beforeY), "the selected row moved on screen").toBeLessThan(80);
    expect(Math.abs(afterScroll - beforeScroll), "the left pane jumped").toBeLessThan(80);
    await expect(row).toBeInViewport();
  }
});
