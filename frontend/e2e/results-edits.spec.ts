import { readFileSync } from "node:fs";
import { expect, test } from "@playwright/test";
import { IDS } from "../mock/ids.ts";
import { MOCK_RESET_PATH } from "../mock/routes.ts";
import { withApiKey } from "./apiKey.ts";

test.beforeEach(async ({ request }) => {
  await request.post(MOCK_RESET_PATH);
});

test("edited observation findings auto-save, survive reload, and appear in JSON and CSV downloads", async ({
  page,
}) => {
  await withApiKey(page);
  await page.goto(`/ui/jobs/${IDS.done}`);
  await expect(page.getByRole("region", { name: "Observations" })).toBeVisible();

  await page.getByRole("button", { name: /fields of observation 1$/ }).click();
  const methodInput = page.getByLabel("Measurement method");
  const sexInput = page.getByLabel("Sex");
  const valueInput = page.getByLabel("Verbatim trait value");

  await methodInput.fill("digital calipers");
  await sexInput.fill("female");
  await valueInput.fill("99.5");
  await valueInput.blur();

  await expect(page.getByText("All changes saved")).toBeVisible();

  // Reload the page completely and verify the persisted edits come back from GET /ets.
  await page.reload();
  await expect(page.getByRole("region", { name: "Observations" })).toBeVisible();
  await expect(page.locator(".results-table tbody tr").first()).toContainText("99.5");

  await page.getByRole("button", { name: /fields of observation 1$/ }).click();
  await expect(page.getByLabel("Measurement method")).toHaveValue("digital calipers");
  await expect(page.getByLabel("Sex")).toHaveValue("female");
  await expect(page.getByLabel("Verbatim trait value")).toHaveValue("99.5");

  // Download CSV and JSON and verify both include the persisted edits.
  const [csvDownload] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("button", { name: "Download CSV" }).click(),
  ]);
  const csvPath = await csvDownload.path();
  expect(csvPath).toBeTruthy();
  const csvText = readFileSync(csvPath as string, "utf-8");
  expect(csvText).toContain("digital calipers");
  expect(csvText).toContain(",female,");
  expect(csvText).toContain(",99.5,");

  const [jsonDownload] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("button", { name: "Download JSON" }).click(),
  ]);
  const jsonPath = await jsonDownload.path();
  expect(jsonPath).toBeTruthy();
  const exported = JSON.parse(readFileSync(jsonPath as string, "utf-8")) as {
    rows: Array<Record<string, unknown>>;
  };
  expect(exported.rows[0].measurementMethod).toBe("digital calipers");
  expect(exported.rows[0].sex).toBe("female");
  expect(exported.rows[0].verbatimTraitValue).toBe("99.5");
});
