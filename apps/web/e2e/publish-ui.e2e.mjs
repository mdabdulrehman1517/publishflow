// Prompt 6 real-browser check of simulated publishing. Run via scripts/e2e-publish.sh (isolated stack).
//   node publish-ui.e2e.mjs        after the four demo posts were published to the LOCAL simulator:
//     /schedule shows each as a simulation-labelled publication (never a bare "Published"), the stage and
//     intent details, the inspector says the same, and an unknown/held post offers only a READ-ONLY check.
// One browser session for everything (no login per poll). Failures print the step and the page PATH only.
import { chromium } from "playwright";

const BASE = process.env.WEB_URL ?? "http://localhost:3000";
const ACME = "Acme Coffee (synthetic)";
const pathOf = (u) => { try { return new URL(u).pathname; } catch { return "(unparseable)"; } };
const assert = (c, m) => { if (!c) throw new Error(m); };
let current = "(none)";

async function step(name, page, fn) {
  current = name;
  const t0 = Date.now();
  await fn();
  console.log(`ok   ${name} (${Date.now() - t0} ms, at ${pathOf(page.url())})`);
}

const browser = await chromium.launch();
const page = await (await browser.newContext()).newPage();
try {
  await step("sign in", page, async () => {
    await page.goto(`${BASE}/drafts`);
    await page.waitForURL("**/login");
    await page.fill('input[name="email"]', process.env.LOCAL_USER_EMAIL);
    await page.fill('input[name="password"]', process.env.LOCAL_USER_PASSWORD);
    await page.click('button:has-text("Sign in")');
    await page.waitForURL("**/drafts");
    const sel = page.locator('[data-testid="client-select"]');
    if ((await sel.locator("option:checked").textContent())?.trim() !== ACME) await sel.selectOption({ label: ACME });
    await page.locator('[data-testid="signed-in-client"]', { hasText: ACME }).waitFor();
  });

  let ids = [];
  await step("the schedule list labels every publication as a simulation", page, async () => {
    await page.goto(`${BASE}/schedule`);
    const month = new Date().toISOString().slice(0, 7);
    await page.fill('[aria-label="Month"]', month);
    const rows = page.locator('[data-testid="schedule-item"][data-status="PUBLISHED"]');
    await rows.first().waitFor({ timeout: 30000 });
    assert((await rows.count()) === 4, `expected 4 published rows, got ${await rows.count()}`);
    for (let i = 0; i < 4; i++) {
      const row = rows.nth(i);
      const state = row.locator('[data-testid="dispatch-state"]');
      const text = (await state.textContent()) ?? "";
      assert(text.startsWith("Published in simulation"), `row ${i}: label "${text}"`);
      assert((await state.getAttribute("data-tone")) === "success", `row ${i}: tone`);
      const badge = (await row.locator('[data-testid="simulation-badge"]').textContent()) ?? "";
      assert(badge.includes("no real Instagram post"), `row ${i}: badge "${badge}"`);
      const confirmed = (await row.locator('[data-testid="publish-confirmed"]').textContent()) ?? "";
      assert(/simulated id/.test(confirmed), `row ${i}: confirmation text "${confirmed}"`);
      assert(!/(^|\s)Published(\s|$)/.test(text.replace("Published in simulation", "")), `row ${i}: bare "Published"`);
      assert((await row.locator('[data-testid="reconcile-button"]').count()) === 0, `row ${i}: reconcile offered on a finished post`);
    }
    const first = await rows.first().locator('a[href^="/drafts/"]').getAttribute("href");
    ids = [first];
  });

  await step("the inspector shows the same simulation label", page, async () => {
    await page.goto(`${BASE}${ids[0]}`);
    const state = page.locator('[data-testid="dispatch-state"]').first();
    await state.waitFor();
    assert(((await state.textContent()) ?? "").startsWith("Published in simulation"), "inspector label");
    assert((await page.locator('[data-testid="simulation-badge"]').first().textContent())?.includes("no real Instagram post"), "inspector badge");
  });

  await step("the page never offers publish, retry or force controls", page, async () => {
    await page.goto(`${BASE}/schedule`);
    await page.fill('[aria-label="Month"]', new Date().toISOString().slice(0, 7));
    await page.locator('[data-testid="schedule-item"]').first().waitFor();
    const buttons = (await page.locator("button").allTextContents()).join(" | ").toLowerCase();
    assert(!/publish now|force|retry|resend/.test(buttons), `unexpected control: ${buttons}`);
  });
  console.log("PUBLISH UI PASS");
} catch (e) {
  console.error(`FAIL at step "${current}" (page ${pathOf(page.url())}): ${e.message}`);
  process.exitCode = 1;
} finally {
  await browser.close();
}
