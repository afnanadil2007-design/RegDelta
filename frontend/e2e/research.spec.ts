import { expect, test } from "@playwright/test";

test("local research keeps citations and the selected date after reload and follow-up", async ({
  page,
  request,
}) => {
  const scope = await request.get("/api/workspace");
  expect(scope.ok()).toBeTruthy();
  expect((await scope.json()).mode).toBe("retrieval");

  const response = await request.get("/api/circulars", {
    params: { q: "Risk disclosure to clients", limit: 25 },
  });
  expect(response.ok()).toBeTruthy();
  const circular = (await response.json()).items.find((item: { issue_date: string | null }) =>
    Boolean(item.issue_date),
  );
  expect(circular, "the indexed corpus contains a dated risk disclosure circular").toBeDefined();
  const day = circular.issue_date;

  await page.goto(`/ask?circular=${circular.id}`);
  const question = `What does ${circular.circular_number} say about risk disclosure?`;
  await page.getByLabel("Question").fill(question);
  await page.getByLabel("As of date").fill(day);
  const first = page.waitForResponse((res) => res.url().endsWith("/api/ask") && res.ok());
  await page.getByRole("button", { name: "Find passages" }).click();
  const initial = await (await first).json();
  expect(initial).toMatchObject({ as_of: day, mode: "retrieval", receipts: [] });
  expect(initial.citations.some((hit: { circular_id: number }) => hit.circular_id === circular.id)).toBe(
    true,
  );
  const citation = page.getByRole("link", { name: "Open cited passage" }).first();
  await expect(citation).toHaveAttribute("href", new RegExp(`/circulars/${circular.id}\\?evidence=`));

  await page.reload();
  await expect(page.getByText(question, { exact: true })).toBeVisible();
  await page.getByLabel("Question").fill("Which part of that circular describes risk disclosure?");
  const next = page.waitForResponse((res) => res.url().endsWith("/api/ask") && res.ok());
  await page.getByRole("button", { name: "Find passages" }).click();
  const followUp = await (await next).json();
  expect(followUp).toMatchObject({
    conversation_id: initial.conversation_id,
    as_of: day,
    mode: "retrieval",
    receipts: [],
  });
  expect(followUp.citations.every((hit: { circular_id: number }) => hit.circular_id === circular.id)).toBe(
    true,
  );
  expect(followUp.citations.length).toBeGreaterThan(0);
  await page.getByRole("link", { name: "Open cited passage" }).first().click();
  await expect(page).toHaveURL(new RegExp(`/circulars/${circular.id}\\?evidence=`));
});
