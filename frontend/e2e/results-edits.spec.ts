import { readFileSync } from "node:fs";
import type { Page } from "@playwright/test";
import { IDS } from "../mock/ids.ts";
import { withApiKey } from "./apiKey.ts";
import { expect, test } from "./fixtures.ts";

test.use({ viewport: { width: 1280, height: 800 } });

function fieldsRoot(page: Page, observationNumber: number) {
  return page.locator(
    `[data-results-fields][data-observation-number="${observationNumber}"]`,
  );
}

function editPanel(page: Page, observationNumber: number) {
  return page.locator(
    `[data-results-fields-edit][data-observation-number="${observationNumber}"]`,
  );
}

async function openObservationFields(page: Page, observationNumber: number) {
  const expand = page.getByRole("button", {
    name: new RegExp(`fields of observation ${observationNumber}$`),
  });
  await expand.click();
  await expect(fieldsRoot(page, observationNumber)).toBeVisible();
}

async function startEditing(page: Page, observationNumber: number) {
  await page.locator("[data-results-table-edit]").click();
  await expect(editPanel(page, observationNumber)).toBeVisible();
}

async function addEtsField(page: Page, observationNumber: number, column: string) {
  const add = editPanel(page, observationNumber).locator("[data-ets-add-field]");
  const option = add.locator(`option[value="${column}"]`);
  if ((await option.count()) > 0) {
    await add.selectOption(column);
    await expect(
      editPanel(page, observationNumber).locator(`[data-ets-field="${column}"]`),
    ).toBeVisible();
  }
}

async function setEtsColumn(page: Page, observationNumber: number, column: string, value: string) {
  const control = editPanel(page, observationNumber).locator(`[data-ets-column="${column}"]`);
  await expect(control).toBeVisible();
  const tagName = await control.evaluate((el) => el.tagName.toLowerCase());
  if (tagName === "select") {
    await control.selectOption(value);
  } else {
    await control.fill(value);
  }
}

function waitForEditsPatch(page: Page) {
  return page.waitForResponse(
    (response) =>
      response.request().method() === "PATCH" &&
      response.url().includes("/ets/edits") &&
      response.ok(),
  );
}

async function stopEditing(page: Page) {
  const patch = waitForEditsPatch(page);
  await page.locator("[data-results-table-edit]").click();
  await patch;
}

test("edited values appear in JSON and CSV downloads", async ({ page }) => {
  const observationNumber = 1;
  await withApiKey(page);
  await page.goto(`/ui/jobs/${IDS.doneTables}`);
  await openObservationFields(page, observationNumber);
  await startEditing(page, observationNumber);

  const method = "digital calipers";
  const sex = "female";
  const value = "99.5";

  await setEtsColumn(page, observationNumber, "verbatimTraitValue", value);
  await addEtsField(page, observationNumber, "sex");
  await setEtsColumn(page, observationNumber, "sex", sex);
  await addEtsField(page, observationNumber, "measurementMethod");
  await setEtsColumn(page, observationNumber, "measurementMethod", method);
  await stopEditing(page);

  const jsonDownload = page.waitForEvent("download");
  await page.getByRole("button", { name: "Download" }).click();
  await page.getByRole("menuitem", { name: "JSON" }).click();
  const jsonPath = await (await jsonDownload).path();
  if (jsonPath === null) {
    throw new Error("JSON download did not write a file");
  }
  const exported = JSON.parse(readFileSync(jsonPath, "utf-8")) as {
    rows: Array<Record<string, string>>;
  };
  expect(exported.rows[0].verbatimTraitValue).toBe(value);
  expect(exported.rows[0].sex).toBe(sex);
  expect(exported.rows[0].measurementMethod).toBe(method);

  const csvDownload = page.waitForEvent("download");
  await page.getByRole("button", { name: "Download" }).click();
  await page.getByRole("menuitem", { name: "CSV" }).click();
  const csvPath = await (await csvDownload).path();
  if (csvPath === null) {
    throw new Error("CSV download did not write a file");
  }
  const csvText = readFileSync(csvPath, "utf-8");
  expect(csvText).toContain(value);
  expect(csvText).toContain(`,${sex},`);
  expect(csvText).toContain(method);
});

test("curator edits persist after Stop editing", async ({ page }) => {
  const observationNumber = 1;
  await withApiKey(page);
  await page.goto(`/ui/jobs/${IDS.done}`);
  await openObservationFields(page, observationNumber);
  await startEditing(page, observationNumber);

  const edited = "e2e curated value";
  await setEtsColumn(page, observationNumber, "verbatimTraitName", edited);
  await stopEditing(page);

  await expect(page.getByRole("cell", { name: edited })).toBeVisible();

  await page.reload();
  await openObservationFields(page, observationNumber);
  await expect(page.getByRole("cell", { name: edited })).toBeVisible();
});

test("Edit loads extractor rows with source=true", async ({ page }) => {
  const observationNumber = 1;
  await withApiKey(page);
  await page.goto(`/ui/jobs/${IDS.done}`);
  await openObservationFields(page, observationNumber);

  const source = page.waitForRequest(
    (request) =>
      request.method() === "GET" &&
      request.url().includes(`/api/jobs/${IDS.done}/ets`) &&
      request.url().includes("source=true"),
  );
  await startEditing(page, observationNumber);
  await source;
});

test("vocab fields persist after Stop editing", async ({ page }) => {
  const observationNumber = 1;
  await withApiKey(page);
  await page.goto(`/ui/jobs/${IDS.done}`);
  await openObservationFields(page, observationNumber);
  await startEditing(page, observationNumber);

  await addEtsField(page, observationNumber, "sex");
  await setEtsColumn(page, observationNumber, "sex", "female");
  await addEtsField(page, observationNumber, "basisOfRecord");
  await setEtsColumn(page, observationNumber, "basisOfRecord", "literatureData");
  await addEtsField(page, observationNumber, "aggregateMeasure");
  await setEtsColumn(page, observationNumber, "aggregateMeasure", "TRUE");
  await stopEditing(page);

  await expect(page.getByText("female", { exact: true })).toBeVisible();
  await expect(page.getByText("literatureData", { exact: true })).toBeVisible();
  await expect(page.getByText("Yes", { exact: true })).toBeVisible();
});

test("unsaved edits auto-save on blur without Stop editing", async ({ page }) => {
  const observationNumber = 1;
  await withApiKey(page);
  await page.goto(`/ui/jobs/${IDS.done}`);
  await openObservationFields(page, observationNumber);
  await startEditing(page, observationNumber);

  const edited = "autosaved on blur";
  const patch = waitForEditsPatch(page);
  await setEtsColumn(page, observationNumber, "verbatimTraitName", edited);
  await editPanel(page, observationNumber)
    .locator('[data-ets-column="verbatimTraitName"]')
    .blur();
  await patch;

  await page.reload();
  await openObservationFields(page, observationNumber);
  await expect(page.getByRole("cell", { name: edited })).toBeVisible();
});

test("unsaved edits flush on pagehide while still in edit mode", async ({ page }) => {
  const observationNumber = 1;
  await withApiKey(page);
  await page.goto(`/ui/jobs/${IDS.done}`);
  await openObservationFields(page, observationNumber);
  await startEditing(page, observationNumber);

  const edited = "saved on pagehide";
  const patch = page.waitForRequest(
    (request) =>
      request.method() === "PATCH" && request.url().includes("/ets/edits"),
  );
  await setEtsColumn(page, observationNumber, "verbatimTraitName", edited);
  await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pagehide")));
  await patch;

  await page.reload();
  await openObservationFields(page, observationNumber);
  await expect(page.getByRole("cell", { name: edited })).toBeVisible();
});