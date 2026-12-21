// Browser check of the Phase 1 flow (T1-02 UI half, T1-09 UI half). Run via scripts/e2e-ui.sh.
//   node draft-ui.e2e.mjs create   -> signs in, saves a caption-only draft, proves stale-tab conflict, prints id
//   node draft-ui.e2e.mjs check ID  -> fresh browser, signs in again, reopens the draft, verifies caption
// Credentials come from the environment (LOCAL_USER_EMAIL / LOCAL_USER_PASSWORD) and are never printed.
import { chromium } from "playwright";

const BASE = process.env.WEB_URL ?? "http://localhost:3000";
const [phase, id] = process.argv.slice(2);
const CAPTION = "UI restart check: caption-only draft";
const fail = (m) => { console.error("FAIL:", m); process.exit(1); };

async function signIn(page) {
  await page.goto(`${BASE}/drafts`);
  await page.waitForURL("**/login");
  await page.fill('input[name="email"]', process.env.LOCAL_USER_EMAIL);
  await page.fill('input[name="password"]', process.env.LOCAL_USER_PASSWORD);
  await page.click('button:has-text("Sign in")');
  await page.waitForURL("**/drafts");
  const badge = await page.textContent('[data-testid="mode-badge"]');
  const who = await page.textContent('[data-testid="signed-in-client"]');
  if (!badge?.includes("Simulation only") || !badge.includes("publishing disabled")) fail("simulation-only badge missing");
  console.log("signed-in header:", who?.trim(), "|", badge?.trim());
}

const browser = await chromium.launch();
try {
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  await signIn(page);

  if (phase === "create") {
    await page.fill("#caption", CAPTION);
    await page.click('button:has-text("Save draft")');
    const link = page.locator('[data-testid="draft-list"] a', { hasText: CAPTION }).first();
    await link.waitFor();
    await link.click();
    await page.waitForURL("**/drafts/*");
    const draftId = page.url().split("/").pop();
    const meta = await page.textContent('[data-testid="draft-meta"]');
    const code = await page.getAttribute('[data-testid="draft-meta"] [data-status]', "data-status");
    if (code !== "DRAFT" || !meta.includes("Draft") || !meta.includes("not scheduled")) fail("draft meta wrong: " + code + " " + meta);

    // T1-09 in the UI: two tabs open the same revision; second save must show a conflict + reload.
    const tab2 = await ctx.newPage();
    await tab2.goto(page.url());
    await tab2.locator('textarea[aria-label="Caption"]').waitFor();
    await page.fill('textarea[aria-label="Caption"]', CAPTION + " (tab 1)");
    await page.click('button:has-text("Save changes")');
    await page.locator('[role="status"]', { hasText: "revision 2" }).waitFor();
    await tab2.fill('textarea[aria-label="Caption"]', "tab 2 stale edit");
    await tab2.click('button:has-text("Save changes")');
    await tab2.locator('[role="alert"]', { hasText: "changed in another tab" }).waitFor();
    await tab2.click('button:has-text("Reload latest")');
    try {
      await tab2.waitForFunction(
        (want) => document.querySelector('textarea[aria-label="Caption"]')?.value === want,
        CAPTION + " (tab 1)", { timeout: 5000 });
    } catch {
      fail("reload did not show the winning revision: " + (await tab2.inputValue('textarea[aria-label="Caption"]')));
    }
    console.log("stale tab: conflict shown, reload shows winner");
    console.log("DRAFT_ID=" + draftId);
  } else if (phase === "check") {
    await page.goto(`${BASE}/drafts/${id}`);
    const box = page.locator('textarea[aria-label="Caption"]');
    await box.waitFor();
    const value = await box.inputValue();
    if (value !== CAPTION + " (tab 1)") fail("caption after restart: " + value);
    const meta = await page.textContent('[data-testid="draft-meta"]');
    console.log("after restart:", JSON.stringify(value), "|", meta.trim());
  } else {
    fail("usage: create | check <id>");
  }
} finally {
  await browser.close();
}
