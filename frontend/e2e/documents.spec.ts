import { expect, test, type Page } from "@playwright/test";

// A one-page fictional fixture with a standard embedded text stream.
function writtenPdf(line: string) {
  const stream = `BT /F1 12 Tf 72 700 Td (${line}) Tj ET\n`;
  const objects = [
    "<< /Type /Catalog /Pages 2 0 R >>",
    "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    `<< /Length ${Buffer.byteLength(stream)} >>\nstream\n${stream}endstream`,
  ];
  let pdf = "%PDF-1.4\n";
  const offsets = objects.map((object, index) => {
    const offset = Buffer.byteLength(pdf);
    pdf += `${index + 1} 0 obj\n${object}\nendobj\n`;
    return `${String(offset).padStart(10, "0")} 00000 n \n`;
  });
  const start = Buffer.byteLength(pdf);
  pdf += `xref\n0 6\n0000000000 65535 f \n${offsets.join("")}trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n${start}\n%%EOF\n`;
  return Buffer.from(pdf);
}

async function choosePdf(page: Page, kind: "policy" | "circular", text: string) {
  await page.goto(`/documents/upload?kind=${kind}`);
  await page.getByLabel("Collection").selectOption(kind);
  const chooser = page.waitForEvent("filechooser");
  await page.getByLabel("Choose a PDF").click();
  await (
    await chooser
  ).setFiles({
    name: `fictional-${kind}.pdf`,
    mimeType: "application/pdf",
    buffer: writtenPdf(text),
  });
  const staged = page.waitForResponse(
    (response) => response.url().includes("/documents/preview?") && response.request().method() === "POST",
    { timeout: 45000 },
  );
  await page.getByRole("button", { name: "Review extracted text" }).click();
  const response = await staged;
  expect(response.ok(), await response.text()).toBeTruthy();
  await expect(page.getByText(text, { exact: true }).first()).toBeVisible();
}

async function publish(page: Page) {
  const published = page.waitForResponse(
    (response) => response.url().endsWith("/publish") && response.request().method() === "POST",
    { timeout: 110000 },
  );
  await page.getByRole("button", { name: "Confirm and index" }).click();
  const response = await published;
  expect(response.ok(), await response.text()).toBeTruthy();
  return response.json() as Promise<{ circular_id: number | null; policy_pack_id: number | null }>;
}

test("uploads and retrieves versioned circulars and policies from real PDFs", async ({ page }) => {
  test.setTimeout(210_000);
  const nonce = Date.now().toString(36).toUpperCase();
  const title = `Fictional Liquidity Manual ${nonce}`;
  for (const version of [1, 2]) {
    await choosePdf(
      page,
      "policy",
      `1. Analysts shall archive liquidity reports weekly. Version ${version} ${nonce}.`,
    );
    await page.getByLabel("Title", { exact: true }).fill(title);
    await page.getByLabel("Version", { exact: true }).fill(String(version));
    await page.getByLabel("Effective date").fill(`202${version + 3}-01-01`);
    if (version === 2) {
      await page.getByLabel("Previous policy version").selectOption({ label: `${title} · 1` });
    }
    await publish(page);
    await expect(page.getByRole("link", { name: "Open policy clauses" })).toBeVisible();
    await page.reload();
    await expect(page.getByRole("heading", { name: title })).toBeVisible();
  }
  await expect(page.getByRole("link", { name: "Previous source version" })).toBeVisible();

  const number = `RD-FICTIONAL/2026/${nonce}`;
  await choosePdf(page, "circular", `1. Brokers shall archive liquidity notices monthly. ${nonce}.`);
  await page.getByLabel("Title", { exact: true }).fill(`Fictional Liquidity Circular ${nonce}`);
  await page.getByLabel("Circular number").fill(number);
  await page.getByLabel("Issue date").fill("2026-01-01");
  await page.getByLabel("Effective date").fill("2026-02-01");
  const result = await publish(page);
  expect(result.circular_id).not.toBeNull();
  await page.getByRole("link", { name: "Open circular and assess" }).click();
  await expect(page).toHaveURL(new RegExp(`/circulars/${result.circular_id}$`));
  await expect(page.getByText(number, { exact: true }).first()).toBeVisible();
  await expect(
    page.getByText("Brokers shall archive liquidity notices monthly.", { exact: false }).first(),
  ).toBeVisible();

  await choosePdf(page, "circular", `1. Brokers shall archive liquidity notices daily. Revision ${nonce}.`);
  await page.getByLabel("Title", { exact: true }).fill(`Fictional Liquidity Revision ${nonce}`);
  await page.getByLabel("Circular number").fill(number);
  await page.getByLabel("Issue date").fill("2026-02-15");
  await page.getByLabel("Effective date").fill("2026-03-01");
  await page.getByLabel("Does this replace an earlier version?").selectOption(String(result.circular_id));
  await page.getByRole("button", { name: "Save review" }).click();
  await expect(page.getByText("Review saved.")).toBeVisible();
  await page.reload();
  await expect(page.getByLabel("Does this replace an earlier version?")).toHaveValue(
    String(result.circular_id),
  );
  const revision = await publish(page);
  expect(revision.circular_id).not.toBe(result.circular_id);
  await expect(page.getByRole("link", { name: "Previous source version" })).toBeVisible();

  for (const [asOf, wanted, excluded] of [
    ["2026-02-28", result.circular_id, revision.circular_id],
    ["2026-03-01", revision.circular_id, result.circular_id],
    ["2026-03-02", revision.circular_id, result.circular_id],
  ] as const) {
    const search = await page.request.post("/api/search", {
      data: { query: "liquidity notices", mode: "lexical", as_of: asOf, top_k: 10 },
    });
    expect(search.ok(), await search.text()).toBeTruthy();
    const hits = (await search.json()).hits.map((hit: { circular_id: number }) => hit.circular_id);
    expect(hits).toContain(wanted);
    expect(hits).not.toContain(excluded);
  }
});
