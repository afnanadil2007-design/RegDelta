import { expect, test, type Page } from "@playwright/test";

import { api, circularByNumber, PINNED_AS_OF, PINNED_CIRCULAR, PINNED_POLICY_NAME } from "./helpers";

/**
 * Screenshot baselines on the seeded synthetic corpus. They were accepted
 * after inspecting each image; a changed image needs the same inspection
 * before `--update-snapshots`, never a blind update. Times and durations are
 * masked because they come from the run, not from the design.
 */

const WIDTHS = [1440, 390] as const;

async function runFor(page: Page): Promise<string> {
  const circular = await circularByNumber(page.request, PINNED_CIRCULAR);
  const runs = await api<{
    items: { run_id: string; status: string; circular_id: number; as_of: string | null }[];
  }>(page.request, "/assessments?limit=50");
  const run = runs.items.find(
    (r) => r.status === "COMPLETED" && r.circular_id === circular.id && r.as_of === PINNED_AS_OF,
  );
  expect(run, "the workflow test leaves a completed run").toBeTruthy();
  return (run as { run_id: string }).run_id;
}

for (const width of WIDTHS) {
  test.describe(`at ${width}px`, () => {
    test.use({ viewport: { width, height: 900 } });

    test("assessment workspace", async ({ page }) => {
      const runId = await runFor(page);
      const detail = await api<{ findings: { id: number; clause_number: string | null }[] }>(
        page.request,
        `/assessments/${runId}`,
      );
      const finding = detail.findings.find((f) => f.clause_number === "A.3") ?? detail.findings[0];
      await page.goto(`/assessments/${runId}?finding=${finding.id}`);
      await expect(page.locator("mark[data-mark=quote]").first()).toBeVisible();
      // The findings rail is sticky, so its place in the image follows the scroll position.
      await page.evaluate(() => window.scrollTo(0, 0));
      await expect(page).toHaveScreenshot(`workspace-${width}.png`, {
        fullPage: true,
        mask: [page.getByText(/^Database up/)],
      });
    });

    test("circular detail", async ({ page }) => {
      const circular = await circularByNumber(page.request, PINNED_CIRCULAR);
      await page.goto(`/circulars/${circular.id}`);
      await expect(page.getByRole("region", { name: "Obligations" })).toBeVisible();
      // The date field starts at today, which would change the image every day.
      await page.getByLabel("Assessment date").fill(PINNED_AS_OF);
      await page.getByRole("checkbox", { name: PINNED_POLICY_NAME }).check();
      await expect(page).toHaveScreenshot(`circular-${width}.png`, {
        fullPage: true,
        // Ingestion time differs per database build, and the upload test names its manual at random.
        mask: [
          page.getByRole("region", { name: "Provenance" }).locator("dd").last(),
          page.getByRole("listitem").filter({ hasText: "Fictional Liquidity Manual" }),
        ],
      });
    });

    test("point in time", async ({ page }) => {
      const circular = await circularByNumber(page.request, PINNED_CIRCULAR);
      await page.goto(`/point-in-time?circular=${circular.id}&as_of=2024-12-01`);
      await expect(page.getByRole("region", { name: "Timeline" })).toBeVisible();
      await expect(page.getByRole("heading", { name: "Regulatory relationships" })).toBeVisible();
      await expect(
        page.getByRole("link", { name: "SEBI/HO/MIRSD/MIRSD_Div1/P/CIR/2024/282" }).last(),
      ).toBeVisible();
      await expect(page).toHaveScreenshot(`point-in-time-${width}.png`, { fullPage: true });
    });
  });
}
