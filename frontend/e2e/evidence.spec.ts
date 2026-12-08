import { IDS } from "../mock/ids.ts";
import { withApiKey } from "./apiKey.ts";
import { expect, test } from "./fixtures.ts";

// On a wide screen the evidence view opens beside the results table. Selecting a row must
// leave the page where it is: a long table puts the row far below the top of the page.
test.use({ viewport: { width: 1280, height: 800 } });

test("field evidence supports keyboard selection, browser history and focus return", async ({
  page,
}) => {
  await withApiKey(page);
  const requests: string[] = [];
  page.on("request", (request) => requests.push(new URL(request.url()).pathname));
  await page.goto(`/ui/jobs/${IDS.doneTables}`);
  await page.getByRole("button", { name: /fields of observation 1$/ }).click();
  const field = page.getByRole("button", {
    name: "Show evidence for Verbatim scientific name of observation 1",
    exact: true,
  });
  await expect(field).toBeVisible();
  expect(
    requests.some((path) => path.endsWith("/artifacts/parser") || path.endsWith("/file")),
  ).toBe(false);
  await expect(page.getByRole("button", { name: /Show evidence for References/ })).toHaveCount(0);
  await field.focus();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/observation=0&field=verbatimScientificName$/);
  await expect(
    page.getByRole("heading", { name: "Evidence for observation 1: Verbatim scientific name" }),
  ).toBeFocused();
  await expect(page.locator(".evidence-quote mark.evidence-field")).toHaveText("Marmoset");
  await expect(page.locator(".pdf-highlight-field")).toHaveCount(1);
  await page.keyboard.press("Escape");
  await expect(field).toBeFocused();
  await expect(page).toHaveURL(new RegExp(`/jobs/${IDS.doneTables}$`));
  await page.goBack();
  await expect(
    page.getByRole("heading", { name: "Evidence for observation 1: Verbatim scientific name" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Show evidence for observation 1", exact: true }).click();
  await expect(page).toHaveURL(/\?observation=0$/);
  await expect(page.locator(".evidence-quote mark.evidence-value")).toHaveText("30");
  await expect(page.locator(".pdf-highlight-value")).toHaveCount(1);
  expect(requests.filter((path) => path.endsWith("/artifacts/extraction"))).toHaveLength(1);
});

test("selecting a row keeps the page where it is", async ({ page }) => {
  await withApiKey(page);
  await page.goto(`/ui/jobs/${IDS.doneFull}`);
  const rows = page.getByRole("region", { name: "Observations" });
  await expect(rows).toBeVisible();

  // The first selection opens the view, the second changes the observation in it. The row
  // stays where it was on screen. The page may move a little: when the view opens, the table
  // gets narrower and its rows taller, and the browser keeps the selected row in place.
  const buttons = page.getByRole("button", { name: /^Show evidence for observation \d+$/ });
  const count = await buttons.count();
  for (const index of [count - 4, count - 1]) {
    const row = buttons.nth(index);
    const number = String(index + 1);
    await row.scrollIntoViewIfNeeded();
    expect(
      await page.evaluate(() => window.scrollY),
      "the row is far down the page",
    ).toBeGreaterThan(800);
    const before = (await row.boundingBox())?.y ?? 0;
    await row.click();
    await expect(page.locator('.pdf-page-frame[data-state="drawn"]')).toBeVisible();
    await expect(
      page.getByRole("heading", { name: `Evidence for observation ${number}` }),
    ).toBeVisible();
    const after = (await row.boundingBox())?.y ?? 0;
    expect(Math.abs(after - before), "the selected row moved on screen").toBeLessThan(50);
    await expect(row).toBeInViewport();
    // The evidence is on screen beside the row.
    await expect(page.locator(".evidence-quote mark.evidence-value").first()).toBeInViewport();
  }
});
