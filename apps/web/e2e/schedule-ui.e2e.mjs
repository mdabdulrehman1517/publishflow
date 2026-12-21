// T4-18 real-browser monthly scheduling demo. Run via scripts/e2e-schedule.sh (isolated stack, sim profile).
//   node schedule-ui.e2e.mjs demo   connect -> upload -> broken preview -> correct -> lost commit answer ->
//                                   reload recovers receipt -> replay -> changed-ID variant -> reschedule/cancel
//   node schedule-ui.e2e.mjs check  after a full stack restart: the same records and receipt remain
// Each step is named; on failure the step and page PATH are printed (never full URLs or tokens).
import { chromium } from "playwright";
import fs from "node:fs";

const MODE = process.argv[2] ?? "demo";
const BASE = process.env.WEB_URL ?? "http://localhost:3000";
const F = "/fixtures";
const OUT = "/out/schedule-demo.json";
const ACME = "Acme Coffee (synthetic)";
const TARGET = "acme_roastery_sim";
const BADGE = "Simulation only · publishing disabled";
const meta = JSON.parse(fs.readFileSync(`${F}/month.json`, "utf8"));
const DAYS = meta.days;

const pathOf = (u) => { try { return new URL(u).pathname; } catch { return "(unparseable)"; } };
let current = "(none)";
const summary = { mode: MODE, month: meta.month, days: DAYS, steps: [] };

async function step(name, page, fn) {
  current = name;
  const t0 = Date.now();
  await fn();
  const line = `ok   ${name} (${Date.now() - t0} ms, at ${pathOf(page.url())})`;
  summary.steps.push(line);
  console.log(line);
}
function assert(cond, msg) { if (!cond) throw new Error(msg); }

async function apiGet(page, path) {
  return page.evaluate(async (p) => {
    const r = await fetch(`/api${p}`, { credentials: "same-origin" });
    return { status: r.status, body: await r.json().catch(() => null) };
  }, path);
}
async function monthList(page, cid, extra = "") {
  const r = await apiGet(page, `/clients/${cid}/schedule?month=${meta.month}&tz=Europe/London&limit=100${extra}`);
  assert(r.status === 200, `schedule list ${r.status}`);
  return r.body;
}

async function signIn(page) {
  await page.goto(`${BASE}/drafts`);
  await page.waitForURL("**/login");
  await page.fill('input[name="email"]', process.env.LOCAL_USER_EMAIL);
  await page.fill('input[name="password"]', process.env.LOCAL_USER_PASSWORD);
  await page.click('button:has-text("Sign in")');
  await page.waitForURL("**/drafts");
  const sel = page.locator('[data-testid="client-select"]');
  if ((await sel.locator("option:checked").textContent())?.trim() !== ACME) await sel.selectOption({ label: ACME });
  await page.locator('[data-testid="signed-in-client"]', { hasText: ACME }).waitFor();
  assert((await page.textContent('[data-testid="sim-badge"]'))?.includes(BADGE), "simulation badge missing");
  assert((await page.textContent('[data-testid="mode-badge"]'))?.includes("publishing disabled"), "mode badge missing");
  const s = await apiGet(page, "/auth/session");
  assert(s.body.live_publishing_enabled === false, "live publishing must be disabled");
  return s.body.active_client_id;
}

async function uploadSet(page, csv) {
  await page.goto(`${BASE}/imports`);
  await page.locator('[data-testid="sim-only"]', { hasText: BADGE }).waitFor();
  await page.setInputFiles('[data-testid="csv-input"]', `${F}/${csv}`);
  await page.setInputFiles('[data-testid="media-input"]', meta.files.map((n) => `${F}/${n}`));
  await page.waitForFunction((n) => document.querySelectorAll('[data-testid="import-files"] li[data-state="ready"]').length === n,
    meta.files.length, { timeout: 180_000 });
  const bad = await page.locator('[data-testid="import-files"] li:not([data-state="ready"])').count();
  assert(bad === 0, `${bad} uploads did not verify`);
}

async function previewCounts(page) {
  await page.click('[data-testid="preview-btn"]');
  await page.locator('[data-testid="preview-counts"]').waitFor();
  return (await page.textContent('[data-testid="preview-counts"]')).trim();
}

const browser = await chromium.launch();
const ctx = await browser.newContext();
ctx.setDefaultTimeout(30_000);
const page = await ctx.newPage();
let exitCode = 0;
try {
  let cid;
  await step("sign in (simulation-only badge, live publishing off)", page, async () => { cid = await signIn(page); });

  if (MODE === "demo") {
    await step("connect Acme to an eligible simulated Business account", page, async () => {
      await page.click('[data-testid="nav-instagram"]');
      await page.waitForURL("**/settings/instagram");
      await page.click('button:has-text("Connect simulated account")');
      await page.waitForURL((u) => u.port === "8020" && u.pathname === "/dialog/oauth");
      await page.check('input[name="person"][value="avery"]');
      await page.click('button[name="decision"][value="allow"]');
      await page.waitForURL((u) => u.pathname === "/settings/instagram");
      await page.getByLabel(`@${TARGET}`).check();
      await page.click('button:has-text("Connect selected account")');
      await page.locator('[data-testid="connection-state"]', { hasText: "Connected" }).waitFor();
    });

    await step(`upload ${meta.files.length} files through the real pipeline (bounded, one request per file)`, page,
      async () => { await uploadSet(page, "broken.csv"); });

    await step(`preview ${DAYS} rows with one missing file: row named, zero posts`, page, async () => {
      const c = await previewCounts(page);
      assert(c.includes(`${DAYS} rows`) && c.includes("1 with errors") && c.includes("posts created so far: 0"), c);
      await page.locator('[data-testid="cannot-commit"]').waitFor();
      const errRow = page.locator('[data-testid="preview-row"][data-outcome="error"]');
      assert(await errRow.count() === 1, "exactly one error row expected");
      const t = await errRow.textContent();
      assert(t.includes("missing-photo.jpg") && t.startsWith(String(meta.broken_row)), `error row text: ${t.slice(0, 120)}`);
      assert((await monthList(page, cid)).total === 0, "a preview must not create posts");
      summary.first_preview = c;
    });

    await step("correct the row in the page, review local times and destination", page, async () => {
      await page.locator('[data-testid="preview-row"][data-outcome="error"] button:has-text("Correct this row")').click();
      await page.fill(`[aria-label="Row ${meta.broken_row} asset_names"]`, "beans-2.jpg");
      await page.click('[data-testid="repreview-btn"]');
      await page.locator('[data-testid="preview-counts"]', { hasText: "0 with errors" }).waitFor();
      const box = await page.textContent('[data-testid="confirm-box"]');
      assert(box.includes(`@${TARGET}`) && box.includes("simulated") && box.includes("PENDING"), box);
      const first = await page.locator('[data-testid="preview-row"]').first().textContent();
      assert(first.includes("09:00 Europe/London (UTC+00:00)") || first.includes("09:00 Europe/London (UTC+01:00)"), first);
      const carousel = await page.locator('[data-testid="preview-row"]').nth(meta.carousel_row - 1).textContent();
      assert(carousel.includes("1. cup-1.jpg, 2. cup-2.jpg, 3. cup-3.jpg"), "carousel order in preview");
    });

    let serverStatus = null;
    await step("confirm once; the answer is lost on the way back (server did commit)", page, async () => {
      await page.route("**/api/clients/*/imports/commits", async (route) => {
        const resp = await route.fetch();
        serverStatus = resp.status();
        await route.abort("connectionreset");
      });
      await page.check('[data-testid="confirm-check"]');
      await page.click('[data-testid="commit-btn"]');
      await page.locator('[data-testid="import-msg"]', { hasText: "connection dropped" }).waitFor();
      await page.unroute("**/api/clients/*/imports/commits");
      assert(serverStatus === 201, `server status ${serverStatus}`);
    });

    await step("reload: the original key recovers the receipt, nothing is committed twice", page, async () => {
      await page.reload();
      await page.locator('[data-testid="receipt-counts"]').waitFor();
      const t = await page.textContent('[data-testid="receipt-counts"]');
      assert(t.includes(`${DAYS} rows: ${DAYS} created, 0 unchanged, 0 kept`), t);
      assert((await page.textContent('[data-testid="import-msg"]')).includes("Recovered"), "recovery message");
      summary.first_run = t.trim();
      summary.first_receipt = (await page.textContent('[data-testid="receipt"] p'))?.replace("Receipt", "").trim();
    });

    await step(`${DAYS} separate records, carousel order preserved`, page, async () => {
      const m = await monthList(page, cid);
      assert(m.total === DAYS && m.counts.PENDING === DAYS, JSON.stringify(m.counts));
      const car = m.items.find((d) => d.external_id?.endsWith(`-${String(meta.carousel_row).padStart(2, "0")}`));
      assert(car && car.media.map((x) => x.display_filename).join("|") === "cup-1.jpg|cup-2.jpg|cup-3.jpg", "carousel order");
      assert(m.items.every((d) => d.destination?.environment === "simulated" && d.destination.account_id.startsWith("sim:")), "simulated ids only");
    });

    await step("replay the same file with a new key: unchanged, no duplicates", page, async () => {
      await uploadSet(page, "month.csv");
      const c = await previewCounts(page);
      assert(c.includes(`${DAYS} unchanged`) && c.includes("0 to schedule"), c);
      await page.check('[data-testid="confirm-check"]');
      await page.click('[data-testid="commit-btn"]');
      const t = await page.locator('[data-testid="receipt-counts"]').textContent();
      assert(t.includes(`0 created, ${DAYS} unchanged`), t);
      assert((await monthList(page, cid)).total === DAYS, "no duplicates");
      summary.retry_run = t.trim();
    });

    await step("changed payload under an existing id: needs review, nothing overwritten", page, async () => {
      await uploadSet(page, "changed.csv");
      const c = await previewCounts(page);
      assert(c.includes("1 with errors") && c.includes(`${DAYS - 1} unchanged`), c);
      const row = await page.locator('[data-testid="preview-row"][data-outcome="error"]').textContent();
      assert(row.includes("not overwritten"), row.slice(0, 160));
      await page.locator('[data-testid="cannot-commit"]').waitFor();
      summary.changed_variant = c;
    });

    await step("reschedule one post and cancel another", page, async () => {
      const m = await monthList(page, cid);
      const [a, b] = m.items;
      await page.goto(`${BASE}/drafts/${a.id}`);
      await page.locator('[data-testid="schedule-panel"]').waitFor();
      await page.fill('[aria-label="Schedule date"]', `${meta.month}-28`);
      await page.fill('[aria-label="Schedule time"]', "18:30");
      await page.check('[data-testid="destination-confirm"] input');
      await page.click('button:has-text("Reschedule")');
      await page.locator('[data-testid="schedule-panel"] [role="status"]', { hasText: "Rescheduled" }).waitFor();
      await page.goto(`${BASE}/drafts/${b.id}`);
      await page.click('button:has-text("Cancel post")');
      await page.click('[role="alertdialog"] button:has-text("Yes, cancel it")');
      await page.locator('[data-testid="schedule-panel"] [role="status"]', { hasText: "Cancelled" }).waitFor();
      const after = await monthList(page, cid);
      assert(after.counts.PENDING === DAYS - 1 && after.counts.CANCELLED === 1, JSON.stringify(after.counts));
      const moved = after.items.find((d) => d.id === a.id);
      assert(moved.schedule.local_date === `${meta.month}-28` && moved.schedule.local_time === "18:30", "rescheduled time");
      summary.rescheduled = a.id; summary.cancelled = b.id; summary.counts_after = after.counts;
    });

    await step("schedule list page shows the counts", page, async () => {
      await page.goto(`${BASE}/schedule`);
      await page.fill('[aria-label="Month"]', meta.month);
      await page.locator('[data-testid="schedule-counts"]', { hasText: `Scheduled: ${DAYS - 1}` }).waitFor();
    });
    fs.writeFileSync(OUT, JSON.stringify(summary, null, 2));
  } else {
    const prior = JSON.parse(fs.readFileSync(OUT, "utf8"));
    await step("after restart: the same records remain", page, async () => {
      const m = await monthList(page, cid);
      assert(m.total === DAYS && m.counts.PENDING === DAYS - 1 && m.counts.CANCELLED === 1, JSON.stringify(m.counts));
      assert(m.items.find((d) => d.id === prior.cancelled)?.status === "CANCELLED", "cancelled post");
      const moved = m.items.find((d) => d.id === prior.rescheduled);
      assert(moved.schedule.local_time === "18:30", "rescheduled time kept");
    });
    await step("after restart: the first receipt is still there", page, async () => {
      const r = await apiGet(page, `/clients/${cid}/imports/batches/${prior.first_receipt}`);
      assert(r.status === 200 && r.body.counts.created === DAYS, `receipt ${r.status}`);
    });
  }
  console.log("SUMMARY " + JSON.stringify({ ...summary, steps: summary.steps.length }));
} catch (e) {
  exitCode = 1;
  console.error(`FAIL at step "${current}" (page ${pathOf(page.url())}): ${e.message.split("\n")[0]}`);
  await page.screenshot({ path: `/out/schedule-fail-${MODE}.png`, fullPage: true }).catch(() => undefined);
} finally {
  await browser.close();
}
process.exit(exitCode);
