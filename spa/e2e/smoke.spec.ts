import { test, expect, Page } from "@playwright/test";

async function walkTabs(page: Page) {
  const consoleErrors: string[] = [];
  const failedReqs: string[] = [];
  page.on("console", (m) => { if (m.type() === "error") consoleErrors.push(m.text()); });
  page.on("requestfailed", (r) => failedReqs.push(`${r.method()} ${r.url()} ${r.failure()?.errorText}`));
  page.on("response", (r) => { if (r.status() >= 500) failedReqs.push(`${r.status()} ${r.url()}`); });
  return { consoleErrors, failedReqs };
}

test("all tabs render against the live backend", async ({ page }) => {
  const errs = await walkTabs(page);
  await page.goto("/");
  for (const [tab, heading] of [
    ["Events", "Events"],
    ["Rules", "Rules"],
    ["Actions", "Actions"],
    ["Profiles", "Profiles"],
    ["Executions", "Executions"],
    ["Settings", "Settings"],
    ["Snapshots", "Configuration snapshots"],
  ]) {
    await page.getByRole("button", { name: tab, exact: true }).or(page.getByRole("link", { name: tab, exact: true })).click();
    await expect(page.getByRole("heading", { name: heading, exact: true })).toBeVisible();
    await expect(page.locator("body")).not.toContainText("Cannot read properties");
  }
  expect(errs.consoleErrors.filter((e) => !e.includes("favicon"))).toEqual([]);
  expect(errs.failedReqs).toEqual([]);
});

test("topic discovery responds through the SPA proxy", async ({ request }) => {
  const response = await request.get("/api/v1/topic/");
  expect(response.status()).toBe(200);
  expect(Array.isArray(await response.json())).toBe(true);
});

test("events page lists a published event", async ({ page }) => {
  // self-seed — don't depend on pre-existing rows (other specs may clear events)
  const receipt = await page.request.post("/api/v1/event/", {
    data: { topic: "demo.cli", data: { via: "playwright" } },
  });
  expect(receipt.status()).toBe(202);
  await page.goto("/");
  await page.getByRole("button", { name: "Events", exact: true }).or(page.getByRole("link", { name: "Events", exact: true })).click();
  await expect(page.locator("body")).toContainText("demo.cli", { timeout: 5000 });
});

test("settings page renders portable settings", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Settings", exact: true }).or(page.getByRole("link", { name: "Settings", exact: true })).click();
  await expect(page.getByLabel("Queue size", { exact: true })).toHaveValue(/^[1-9]\d*$/);
});
