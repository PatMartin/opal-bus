import { test, expect, Page } from "@playwright/test";

/**
 * These tests mutate configuration and clear events. Use a disposable backend.
 * Run: npm run test:e2e (with `opal-bus-svc` and `npm run dev` running).
 */
test.describe.configure({ mode: "serial" });

const SUFFIX = Date.now().toString(36);
const ACTION_ID = `pw_echo_${SUFFIX}`;
const RULE_ID = `pw_rule_${SUFFIX}`;
const TOPIC = `pw.demo.${SUFFIX}`;

async function tab(page: Page, name: string) {
  await page
    .getByRole("button", { name, exact: true })
    .or(page.getByRole("link", { name, exact: true }))
    .click();
}

const ACTION_JSON = (id: string) =>
  `{"id":"${id}","type":"python","enabled":true,"module":"opal_event.plugins.example","function":"handle_event","timeout_seconds":5}`;
const RULE_JSON = (id: string, topic: string) =>
  `{"id":"${id}","enabled":true,"topic":"${topic}","conditions":[],"actions":["${ACTION_ID}"]}`;

test.describe("SPA full workflows", () => {
  test.beforeEach(async ({ page }) => {
    page.on("dialog", (d) => void d.accept()); // delete confirmations
    await page.goto("/");
  });

  test("published event appears in filtered history", async ({ page }) => {
    await tab(page, "Events");
    await page.getByLabel("Topic", { exact: true }).fill(TOPIC);
    await page.getByLabel("Data (JSON)", { exact: true }).fill('{"pw": true}');
    await page.getByRole("button", { name: "Publish" }).click();
    await expect(page.locator("body")).toContainText(/accepted|published/i, { timeout: 5000 });

    // row appears in the list
    await expect(page.locator("tr", { hasText: TOPIC }).first()).toBeVisible({ timeout: 8000 });

    // filter narrows to just our topic
    await page.getByLabel("Filter by topic").fill(TOPIC);
    await page.getByRole("button", { name: "Refresh" }).click();
    await expect(page.locator("tr", { hasText: TOPIC })).toHaveCount(1);
  });

  test("invalid JSON keeps Publish disabled", async ({ page }) => {
    await tab(page, "Events");
    await page.getByLabel("Topic", { exact: true }).fill("pw.invalid");
    await page.getByLabel("Data (JSON)", { exact: true }).fill("{not json");
    await expect(page.getByRole("button", { name: "Publish" })).toBeDisabled();
  });

  test("action lifecycle: create → execute → enabled toggle", async ({ page }) => {
    await tab(page, "Actions");
    await page.getByLabel("Action JSON", { exact: true }).fill(ACTION_JSON(ACTION_ID));
    await page.getByRole("button", { name: "Create" }).click();
    await expect(page.locator("tr", { hasText: ACTION_ID })).toBeVisible({ timeout: 5000 });

    // manual execute
    await page.getByLabel("Action ID").selectOption(ACTION_ID);
    await page.getByLabel("Event JSON", { exact: true }).fill('{"topic": "pw.manual", "data": {"via": "spa"}}');
    await page.getByRole("button", { name: "Execute", exact: true }).click();
    await expect(page.locator("body")).toContainText(/queued|accepted|succeeded|submitted/i, { timeout: 5000 });

    // toggle enabled off → on
    const row = page.getByRole("row").filter({ has: page.getByRole("cell", { name: ACTION_ID, exact: true }) });
    await row.getByRole("button", { name: "Disable", exact: true }).click();
    await expect(row.getByRole("button", { name: "Enable", exact: true })).toBeVisible();
    await row.getByRole("button", { name: "Enable", exact: true }).click();
    await expect(row.getByRole("button", { name: "Disable", exact: true })).toBeVisible();
  });

  test("rule lifecycle: create → dry-run test", async ({ page }) => {
    await tab(page, "Rules");
    await page.getByLabel("Rule JSON", { exact: true }).fill(RULE_JSON(RULE_ID, TOPIC));
    await page.getByRole("button", { name: "Create" }).click();
    await expect(page.locator("tr", { hasText: RULE_ID })).toBeVisible({ timeout: 5000 });

    await page.getByLabel("Rule ID").selectOption(RULE_ID);
    await page.getByLabel("Sample event JSON", { exact: true }).fill(`{"topic": "${TOPIC}", "data": {}}`);
    await page.getByRole("button", { name: "Test", exact: true }).click();
    await expect(page.getByText("Matched: yes", { exact: true })).toBeVisible();
  });

  test("rule-dispatched event produces an execution with detail", async ({ page }) => {
    await tab(page, "Events");
    await page.getByLabel("Topic", { exact: true }).fill(TOPIC);
    await page.getByLabel("Data (JSON)", { exact: true }).fill('{"fired": "by-rule"}');
    await page.getByRole("button", { name: "Publish" }).click();
    await expect(page.getByText(/^Accepted:/)).toBeVisible();

    await tab(page, "Executions");
    const row = page.getByRole("row").filter({ has: page.getByRole("cell", { name: RULE_ID, exact: true }) });
    await expect(row.getByRole("cell", { name: "completed", exact: true })).toBeVisible({ timeout: 8000 });
    const executionId = await row.getByRole("cell").first().innerText();
    await row.click();
    await expect(page.getByRole("heading", { name: `Execution ${executionId} Close`, exact: true })).toBeVisible();
  });

  test("settings: edit queue_size, save, persists across reload", async ({ page }) => {
    await tab(page, "Settings");
    const input = page.getByLabel("Queue size", { exact: true });
    const original = await input.inputValue();
    await input.fill(String(Number(original) + 5));
    await page.getByRole("button", { name: "Save" }).click();
    await expect(page.getByText("Saved.", { exact: true })).toBeVisible();

    await page.reload();
    await tab(page, "Settings");
    await expect(page.getByLabel("Queue size", { exact: true })).toHaveValue(String(Number(original) + 5), { timeout: 5000 });

    // restore
    await input.fill(original);
    const restored = page.waitForResponse((response) =>
      response.request().method() === "PUT" && response.url().endsWith("/config/setting/execution.queue_size"),
    );
    await page.getByRole("button", { name: "Save" }).click();
    expect((await restored).ok()).toBe(true);
  });

  test("snapshot: download, validate and load round-trip", async ({ page }) => {
    await tab(page, "Snapshots");
    const downloadPromise = page.waitForEvent("download");
    await page.getByRole("button", { name: "Download snapshot", exact: true }).click();
    const download = await downloadPromise;
    const fileName = download.suggestedFilename();
    const path = test.info().outputPath(fileName);
    await download.saveAs(path);
    await page.getByLabel("Snapshot file (.json)").setInputFiles(path);
    await expect(page.getByText(`${fileName} is valid.`, { exact: true })).toBeVisible();
    await page.getByRole("button", { name: `Load ${fileName}`, exact: true }).click();
    await expect(page.getByText("Snapshot applied.", { exact: true })).toBeVisible();
  });

  test("clear all events (confirm dialog)", async ({ page }) => {
    await tab(page, "Events");
    const rows = page.getByRole("row").filter({ has: page.getByRole("cell", { name: TOPIC, exact: true }) });
    await expect(rows.first()).toBeVisible();
    const cleared = page.waitForResponse((response) =>
      response.request().method() === "DELETE" && response.url().endsWith("/api/v1/event/"),
    );
    await page.getByRole("button", { name: "Clear all events" }).click();
    expect((await cleared).status()).toBe(204);
    await expect(page.getByText(/^No events stored/)).toBeVisible();
  });

  test("cleanup: delete test rule and action", async ({ page }) => {
    await tab(page, "Rules");
    const ruleRow = page.locator("tr", { hasText: RULE_ID });
    await ruleRow.getByRole("button", { name: /delete/i }).click();
    await expect(ruleRow).toHaveCount(0);
    await tab(page, "Actions");
    const actionRow = page.locator("tr", { hasText: ACTION_ID });
    await actionRow.getByRole("button", { name: /delete/i }).click();
    await expect(actionRow).toHaveCount(0);
  });
});
