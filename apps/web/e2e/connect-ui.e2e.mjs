// T2-13 real-browser check of the simulated Instagram connection. Run via scripts/e2e-connect.sh.
// Steps: sign in -> choose Acme -> connect -> synthetic consent -> choose the account from results page
// two -> reload -> switch to Birch (isolation) -> back -> confirmed disconnect -> open a pre-existing
// draft (still unscheduled). Each step is named; on failure the step name and the page *path* are
// printed. Full URLs are never printed because the callback URL carries a one-time code and state.
import { chromium } from "playwright";

const BASE = process.env.WEB_URL ?? "http://localhost:3000";
const ACME = "Acme Coffee (synthetic)";
const BIRCH = "Birch Studio (synthetic)";
const TARGET = "acme_roastery_sim"; // served on the simulator's second results page
const STEP_TIMEOUT = 20_000;

const pathOf = (u) => { try { return new URL(u).pathname; } catch { return "(unparseable)"; } };
let current = "(none)";
const results = [];

async function step(name, page, fn) {
  current = name;
  const t0 = Date.now();
  await fn();
  results.push(`ok   ${name} (${Date.now() - t0} ms, at ${pathOf(page.url())})`);
  console.log(results.at(-1));
}

function assert(cond, msg) { if (!cond) throw new Error(msg); }

async function chooseClient(page, name) {
  const sel = page.locator('[data-testid="client-select"]');
  const label = await sel.locator("option:checked").textContent();
  if (label?.trim() !== name) await sel.selectOption({ label: name });
  await page.locator('[data-testid="signed-in-client"]', { hasText: name }).waitFor();
}

async function stateText(page) {
  return (await page.locator('[data-testid="connection-state"]').textContent())?.trim();
}

const browser = await chromium.launch();
const ctx = await browser.newContext();
ctx.setDefaultTimeout(STEP_TIMEOUT);
const page = await ctx.newPage();
let exitCode = 0;
try {
  await step("sign in", page, async () => {
    await page.goto(`${BASE}/drafts`);
    await page.waitForURL("**/login");
    await page.fill('input[name="email"]', process.env.LOCAL_USER_EMAIL);
    await page.fill('input[name="password"]', process.env.LOCAL_USER_PASSWORD);
    await page.click('button:has-text("Sign in")');
    await page.waitForURL("**/drafts");
    assert((await page.textContent('[data-testid="mode-badge"]'))?.includes("publishing disabled"), "publishing-disabled badge missing");
    assert(await page.locator('[data-testid="provider-badge"]').isVisible(), "simulated provider badge missing (is INSTAGRAM_PROVIDER_MODE=simulated?)");
  });

  await step("choose client Acme and open Instagram settings", page, async () => {
    await chooseClient(page, ACME);
    await page.click('[data-testid="nav-instagram"]');
    await page.waitForURL("**/settings/instagram");
    await page.locator('[data-testid="connection-state"]').waitFor();
    assert(await page.locator('[data-testid="simulated-badge"]').isVisible(), "panel must say the provider is simulated");
  });

  await step("precondition: start from not connected", page, async () => {
    const chooserOpen = await page.locator('[data-testid="chooser"]').isVisible();
    if (chooserOpen) await page.click('[data-testid="chooser"] button:has-text("Cancel")');
    if ((await stateText(page)) !== "Not connected") {
      await page.click('button:has-text("Disconnect…")');
      await page.click('button:has-text("Yes, disconnect")');
      await page.locator('[data-testid="connection-state"]', { hasText: "Not connected" }).waitFor();
    }
  });

  await step("connect opens synthetic consent page", page, async () => {
    await page.click('button:has-text("Connect simulated account")');
    await page.waitForURL((u) => u.port === "8020" && u.pathname === "/dialog/oauth");
    assert((await page.textContent("body"))?.toLowerCase().includes("simulat"), "consent page must identify itself as simulated");
  });

  await step("consent as avery and allow", page, async () => {
    await page.check('input[name="person"][value="avery"]');
    await page.click('button[name="decision"][value="allow"]');
    await page.waitForURL((u) => u.pathname === "/settings/instagram" && u.search === "");
  });

  await step("chooser lists page-two account; ineligible rows explain why", page, async () => {
    const chooser = page.locator('[data-testid="chooser"]');
    await chooser.waitFor();
    await chooser.getByLabel(`@${TARGET}`).waitFor();
    const n = await chooser.locator('input[type="radio"]').count();
    assert(n >= 3, `expected several candidates, saw ${n}`);
    const reasons = await chooser.locator('[data-testid="ineligible-reason"]').count();
    console.log(`     chooser: ${n} rows, ${reasons} ineligible with a reason`);
  });

  await step(`select @${TARGET} explicitly and connect`, page, async () => {
    await page.getByLabel(`@${TARGET}`).check();
    await page.click('button:has-text("Connect selected account")');
    await page.locator('[data-testid="connection-state"]', { hasText: "Connected" }).waitFor();
    const who = await page.textContent('[data-testid="connected-username"]');
    assert(who?.includes(TARGET) && who.includes("simulated"), `wrong account shown: ${who}`);
  });

  await step("reload keeps the connection under Acme", page, async () => {
    await page.reload();
    await page.locator('[data-testid="connection-state"]', { hasText: "Connected" }).waitFor();
    assert((await page.textContent('[data-testid="connected-username"]'))?.includes(TARGET), "connection lost on reload");
    assert(!/[?&](code|state)=/.test(page.url()), "URL still carries callback parameters");
  });

  await step("switch to Birch: nothing disclosed, editor cannot connect", page, async () => {
    await chooseClient(page, BIRCH);
    await page.locator('[data-testid="connection-state"]').waitFor();
    assert(pathOf(page.url()) === "/settings/instagram", "client switch left the settings page");
    const body = await page.textContent("body");
    assert(!body?.includes(TARGET), "Acme's handle is visible under Birch");
    assert((await stateText(page)) !== "Connected", "Birch must not show a connection");
    assert((await page.locator('button:has-text("Connect simulated account")').count()) === 0, "editor must not see Connect");
    assert(await page.locator('[data-testid="role-note"]').isVisible(), "role note missing for editor");
  });

  await step("switch back to Acme: still connected", page, async () => {
    await chooseClient(page, ACME);
    await page.locator('[data-testid="connection-state"]', { hasText: "Connected" }).waitFor();
  });

  await step("confirmed disconnect", page, async () => {
    await page.click('button:has-text("Disconnect…")');
    await page.locator('[role="alertdialog"]').waitFor();
    await page.click('button:has-text("Yes, disconnect")');
    await page.locator('[data-testid="connection-state"]', { hasText: "Not connected" }).waitFor();
    assert((await page.textContent('[data-testid="banner"]'))?.includes("Drafts for this client were not changed"), "disconnect banner missing");
  });

  await step("open a pre-existing draft: still DRAFT and unscheduled", page, async () => {
    await page.click('a:has-text("Drafts")');
    await page.waitForURL("**/drafts");
    const first = page.locator('[data-testid="draft-list"] a').first();
    await first.waitFor();
    await first.click();
    await page.waitForURL("**/drafts/*");
    const meta = await page.textContent('[data-testid="draft-meta"]');
    const code = await page.getAttribute('[data-testid="draft-meta"] [data-status]', "data-status");
    assert(code === "DRAFT" && meta?.includes("Draft") && meta.includes("not scheduled"), `draft meta wrong: ${code} ${meta}`);
    console.log(`     opened draft ${pathOf(page.url()).split("/").pop()}: ${meta?.trim()}`);
  });

  console.log(`PASS T2-13: ${results.length} steps`);
} catch (e) {
  exitCode = 1;
  const msg = String(e?.message ?? e).split("\n")[0].replace(/(code|state)=[^&\s"']+/g, "$1=[REDACTED]");
  console.error(`FAIL at step "${current}" (page path ${pathOf(page.url())}): ${msg}`);
  const visible = (await page.locator("body").innerText().catch(() => "")).replace(/\s+/g, " ").slice(0, 400);
  console.error(`     visible text: ${visible.replace(/(code|state)=[^&\s"']+/g, "$1=[REDACTED]")}`);
} finally {
  await browser.close();
}
process.exit(exitCode);
