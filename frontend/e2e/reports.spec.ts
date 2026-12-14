import { readFile } from "node:fs/promises";

import { expect, test } from "@playwright/test";

import { api } from "./helpers";

test("the report preview and downloaded PDF share a saved revision", async ({ page, request }, testInfo) => {
  const assessments = await api<{ items: { run_id: string; status: string }[] }>(request, "/assessments");
  const run = assessments.items.find((item) => item.status === "COMPLETED");
  expect(run, "the workflow project creates a completed assessment").toBeDefined();

  await page.goto(`/reports/${run!.run_id}`);
  const preview = page.frameLocator('iframe[title="Management report preview"]');
  await expect(preview.getByRole("heading", { name: "Regulatory impact report" })).toBeVisible();
  await expect(page.getByLabel("Include private source text and analysis")).not.toBeChecked();
  await expect(page.getByLabel("Include analyst notes and draft edits")).not.toBeChecked();

  await page.getByRole("button", { name: "Save a PDF revision" }).click();
  const download = page.waitForEvent("download");
  await page.getByRole("link", { name: "Download saved PDF" }).click();
  const file = await download;
  expect(await file.failure()).toBeNull();
  const bytes = await readFile(await file.path());
  expect(bytes.subarray(0, 4).toString()).toBe("%PDF");
  await file.saveAs(testInfo.outputPath("downloaded-report.pdf"));
  await page.reload();
  await expect(page.getByText("Matches the current decisions").first()).toBeVisible();
  await expect(
    page.getByRole("link", { name: "Open revision HTML preview in a new tab" }).first(),
  ).toHaveAttribute("href", /report\.html\?revision=[0-9a-f-]{36}$/);
});

test("an accepted action can be assigned, closed and reopened after reload", async ({ page, request }) => {
  const assessments = await api<{ items: { run_id: string; status: string }[] }>(request, "/assessments");
  const run = assessments.items.find((item) => item.status === "COMPLETED");
  expect(run, "the disposable database contains a completed assessment").toBeDefined();

  await page.goto(`/assessments/${run!.run_id}`);
  await page.getByRole("listbox").getByRole("option").first().click();
  await page.getByText("Proposed policy change and review notes", { exact: true }).click();
  await page
    .getByRole("textbox", { name: /Proposed replacement text|Proposed insertion/ })
    .fill("Record the analyst’s review in the fictional policy register.");
  await page.getByRole("button", { name: "Accept", exact: true }).click();
  await expect(page.getByRole("status").filter({ hasText: "Accepted. Saved." })).toBeAttached();
  const findingId = new URL(page.url()).searchParams.get("finding");
  await page.goto(`/reports/actions?run=${run!.run_id}`);
  await page.getByLabel("Analyst decision").selectOption("ACCEPTED");
  const row = page.locator("li").filter({
    has: page.locator(`a[href="/assessments/${run!.run_id}?finding=${findingId}"]`).filter({
      hasText: "Open evidence and update review",
    }),
  });
  await row.getByRole("textbox", { name: "Action owner" }).fill("Policy operations");
  await row.getByRole("checkbox", { name: "Mark closed" }).check();
  await row.getByRole("button", { name: "Save action" }).click();
  await expect(row.getByRole("status")).toHaveText("Action closed · Policy operations");
  await page.reload();
  await expect(row.getByRole("status")).toHaveText("Action closed · Policy operations");
  await row.getByRole("checkbox", { name: "Mark closed" }).uncheck();
  await row.getByRole("button", { name: "Save action" }).click();
  await expect(row.getByRole("status")).toHaveText("Action open · Policy operations");
  await row.getByRole("textbox", { name: "Action owner" }).fill("");
  await row.getByRole("button", { name: "Save action" }).click();
  await expect(row.getByRole("status")).toHaveText("Action open · Unassigned");
});
