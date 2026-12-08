import type { Page } from "@playwright/test";
import { IDS, LONG_NAME, STORED_SUM } from "../mock/ids.ts";
import { withApiKey } from "./apiKey.ts";
import { expect, test } from "./fixtures.ts";

// Every page and view at 360 px, the narrowest phone width #323 asks for. A page fails when
// it scrolls sideways: a wide table, a long file name or a grid that does not wrap.
test.use({ viewport: { width: 360, height: 740 } });

async function expectNoSidewaysScroll(page: Page) {
  await page.evaluate(() => document.fonts.ready);
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow, "the page scrolls sideways at 360 px").toBe(0);
}

test("the API key screen", async ({ page }) => {
  await page.goto("/ui/");
  await expect(page.getByLabel("API key")).toBeVisible();
  await expectNoSidewaysScroll(page);
});

test("the API key page with a stored key", async ({ page }) => {
  await withApiKey(page);
  await page.goto("/ui/key");
  await expect(page.getByRole("button", { name: "Forget key" })).toBeVisible();
  await expectNoSidewaysScroll(page);
});

test("the dashboard", async ({ page }) => {
  await withApiKey(page);
  await page.goto("/ui/");
  await expect(page.getByRole("table")).toBeVisible();
  await expect(page.getByText("Up").first()).toBeVisible();
  await expectNoSidewaysScroll(page);
});

test("Start a job with files in the list", async ({ page }) => {
  await withApiKey(page);
  await page.goto("/ui/jobs/new");
  const pdf = (name: string, content = "%PDF-1.7\n") => ({
    name,
    mimeType: "application/pdf",
    buffer: Buffer.from(content),
  });
  await page
    .getByLabel("Add PDF files")
    .setInputFiles([pdf(LONG_NAME), pdf("b.pdf", "%PDF-1.7\nnew"), pdf(`copy-${LONG_NAME}`)]);
  await expect(page.getByRole("list", { name: "Files" })).toBeVisible();
  // The first file is the stored PDF, whose long title is in the note. The copy of it under
  // another long name is taken out, and the notice names both files.
  await expect(page.getByText(/Already in BioParser as/)).toHaveCount(1);
  await expect(page.getByText(/not added: it is the same PDF as/)).toBeVisible();
  await expectNoSidewaysScroll(page);
});

test("Start a job with a PDF already in BioParser", async ({ page }) => {
  await withApiKey(page);
  await page.goto("/ui/jobs/new");
  await page.getByLabel("Or add a PDF already in BioParser").selectOption(STORED_SUM);
  await page.getByRole("button", { name: "Add to list", exact: true }).click();
  await expect(page.getByRole("list", { name: "Files" })).toBeVisible();
  await expect(page.getByText(/Already in BioParser as/)).toBeVisible();
  await expectNoSidewaysScroll(page);
});

test("Enter in an upload title does not start jobs", async ({ page }) => {
  await withApiKey(page);
  let uploads = 0;
  await page.route("**/api/documents", (route) => {
    // The page also lists the stored PDFs when it opens; only a POST is an upload.
    if (route.request().method() !== "POST") return route.fallback();
    uploads += 1;
    return route.fulfill({
      status: 400,
      json: { detail: { code: "invalid_pdf", message: "Test upload rejected" } },
    });
  });
  await page.goto("/ui/jobs/new");
  await page.getByLabel("Add PDF files").setInputFiles(
    // Different bytes: the page keeps only one of two files that are the same PDF.
    ["a.pdf", "b.pdf"].map((name) => ({
      name,
      mimeType: "application/pdf",
      buffer: Buffer.from(`%PDF-1.7\n%${name}\n`),
    })),
  );
  const first = page.getByRole("textbox", { name: "Title for a.pdf", exact: true });
  const second = page.getByRole("textbox", { name: "Title for b.pdf", exact: true });
  await first.fill("First paper");
  await first.press("Enter");
  await expect(first).toBeEnabled();
  await second.fill("Second paper");
  await second.press("Enter");
  await expect(second).toBeEnabled();
  await expect(first).toHaveValue("First paper");
  await expect(second).toHaveValue("Second paper");
  expect(uploads).toBe(0);
  await page.getByRole("button", { name: "Start jobs", exact: true }).click();
  await expect.poll(() => uploads).toBe(2);
});

test("a queued job", async ({ page }) => {
  await withApiKey(page);
  await page.goto(`/ui/jobs/${IDS.queued}`);
  await expect(page.getByText("Status: queued")).toBeVisible();
  await expectNoSidewaysScroll(page);
});

test("a failed job", async ({ page }) => {
  await withApiKey(page);
  await page.goto(`/ui/jobs/${IDS.failedParsing}`);
  await expect(page.getByText("Job failed:")).toBeVisible();
  await expectNoSidewaysScroll(page);
});

test("editing a document title", async ({ page }) => {
  await withApiKey(page);
  // Use a finished job (which does not poll) so the test exercises the cache update itself.
  await page.goto(`/ui/jobs/${IDS.done}`);
  await page.getByRole("button", { name: "Edit title" }).click();
  const input = page.getByRole("textbox", { name: "Title", exact: true });
  await expect(input).toBeFocused();
  const title = "A-long-document-title-".repeat(12);
  await input.fill(title);
  await expectNoSidewaysScroll(page);
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByRole("heading", { name: title, exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Edit title" })).toBeFocused();
  await expectNoSidewaysScroll(page);
  await page.getByRole("button", { name: "Edit title" }).click();
  await input.fill("");
  await input.press("Enter");
  await expect(
    page.getByRole("heading", { name: "done, table cells.pdf", exact: true }),
  ).toBeVisible();
  await expectNoSidewaysScroll(page);
});

test("a done job's results", async ({ page }) => {
  await withApiKey(page);
  await page.goto(`/ui/jobs/${IDS.done}`);
  await expect(page.getByRole("region", { name: "Observations" })).toBeVisible();
  // The row's fields open in a row below it (#402), which must not widen the page either.
  await page.getByRole("button", { name: /fields of observation 1$/ }).click();
  await expect(page.locator(".results-fields")).toBeVisible();
  // The list fits the table's scroll box, so it reads without scrolling the table sideways.
  const room = await page.evaluate(() => {
    const box = document.querySelector(".results-scroll");
    const list = document.querySelector(".results-fields");
    return box && list ? box.clientWidth - list.getBoundingClientRect().width : -1;
  });
  expect(room, "the field list is wider than the table's box").toBeGreaterThanOrEqual(0);
  await expectNoSidewaysScroll(page);
});

test("the question before a job is deleted", async ({ page }) => {
  await withApiKey(page);
  await page.goto(`/ui/jobs/${IDS.done}`);
  await page.getByRole("button", { name: "Delete job" }).click();
  await expect(page.getByText(/Delete this job\?/)).toBeVisible();
  await expectNoSidewaysScroll(page);
});

test("the evidence view with the PDF page", async ({ page }) => {
  await withApiKey(page);
  await page.goto(`/ui/jobs/${IDS.done}?observation=0`);
  await expect(page.locator('.pdf-page-frame[data-state="drawn"]')).toBeVisible();
  await expectNoSidewaysScroll(page);
});

test("field evidence at phone width", async ({ page }) => {
  await withApiKey(page);
  await page.goto(`/ui/jobs/${IDS.done}`);
  await page.getByRole("button", { name: /fields of observation 1$/ }).click();
  const field = page.getByRole("button", {
    name: "Show evidence for Verbatim scientific name of observation 1",
    exact: true,
  });
  await field.click();
  await expect(page.locator('.pdf-page-frame[data-state="drawn"]')).toBeVisible();
  await expect(page.locator(".evidence-quote mark.evidence-field")).toBeInViewport();
  await expectNoSidewaysScroll(page);
  await page.getByRole("button", { name: "Close", exact: true }).click();
  await expect(field).toBeFocused();
  await expectNoSidewaysScroll(page);
});

test("the not-found page", async ({ page }) => {
  await withApiKey(page);
  await page.goto("/ui/no-such-page");
  await expect(page.getByRole("heading", { name: "Page not found" })).toBeVisible();
  await expectNoSidewaysScroll(page);
});
