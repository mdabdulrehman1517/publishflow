// Real-browser smoke test of the product UI against the isolated demo stack (scripts/demo.sh up + seed + pack).
//   WEB_URL=http://localhost:3100 PACK=<dir with campaign.csv and media> OUT=<screenshot dir> node demo-ui.e2e.mjs
// It creates one post, schedules, reschedules and cancels it, and (first run only) imports the packed month.
// Every page number is compared with the API. Credentials come from the environment and are never printed.
import { chromium } from "playwright";
import fs from "node:fs";
import path from "node:path";

const BASE = process.env.WEB_URL ?? "http://localhost:3100";
const { PACK, OUT, CHANNEL } = process.env;
const ACME = "Acme Coffee (synthetic)";
const BIRCH = "Birch Studio (synthetic)";
const assert = (c, m) => { if (!c) throw new Error(m); };
const id = (t) => `[data-testid="${t}"]`;
let current = "(none)";

const browser = await chromium.launch({ channel: CHANNEL });
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, timezoneId: "America/New_York" });
ctx.setDefaultTimeout(15_000);
const page = await ctx.newPage();
const problems = [];
page.on("pageerror", (e) => problems.push(`page error: ${e.message}`));
page.on("response", (r) => { if (r.status() >= 500) problems.push(`${r.status()} ${new URL(r.url()).pathname}`); });
page.on("request", (r) => { const h = new URL(r.url()).hostname; if (!["localhost", "127.0.0.1", ""].includes(h)) problems.push(`external request to ${h}`); });

async function step(name, fn) {
  current = name;
  const t0 = Date.now();
  await fn();
  console.log(`ok   ${name} (${Date.now() - t0} ms)`);
}
const shot = (n) => (OUT ? page.screenshot({ path: path.join(OUT, `${n}.png`) }) : undefined);
const get = (p) => page.evaluate(async (u) => { const r = await fetch(`/api${u}`); return { status: r.status, body: await r.json() }; }, p);
const chooseClient = async (name) => {
  await page.selectOption(id("client-select"), { label: name });
  await page.locator(id("signed-in-client"), { hasText: name }).waitFor();
};
const cellOf = (postId) => page.locator(id("calendar-day"), { has: page.locator(`[data-id="${postId}"]`) });
const pad = (n) => String(n).padStart(2, "0");
const zoneMonth = (tz) => new Intl.DateTimeFormat("en-CA", { timeZone: tz, year: "numeric", month: "2-digit" }).format(new Date()).slice(0, 7);

try {
  let acme, birch, postId;
  await step("real sign-in lands on the dashboard; a wrong password does not", async () => {
    await page.goto(BASE);
    await page.waitForURL("**/login");
    await page.fill('input[name="email"]', process.env.LOCAL_USER_EMAIL);
    await page.fill('input[name="password"]', "wrong-password-000");
    await page.click('button:has-text("Sign in")');
    await page.locator('[role="alert"]').first().waitFor();
    await shot("login");
    await page.fill('input[name="password"]', process.env.LOCAL_USER_PASSWORD);
    await page.click('button:has-text("Sign in")');
    await page.waitForURL("**/dashboard");
    const s = (await get("/auth/session")).body;
    assert(s.live_publishing_enabled === false, "live publishing must be off");
    acme = s.memberships.find((m) => m.name === ACME); birch = s.memberships.find((m) => m.name === BIRCH);
    await chooseClient(ACME);
  });

  const month = zoneMonth(acme.timezone);
  const [y, m] = month.split("-").map(Number);
  const next = m === 12 ? `${y + 1}-01` : `${y}-${pad(m + 1)}`;
  const monthApi = async (mo, tz = acme.timezone) => (await get(`/clients/${acme.client_id}/schedule?month=${mo}&tz=${tz}&limit=100`)).body;

  await step("dashboard numbers equal the API's counts", async () => {
    await page.locator(id("stat-total")).waitFor();
    const c = (await monthApi(month)).counts;
    const sum = (...k) => k.reduce((n, x) => n + (c[x] ?? 0), 0);
    const want = { published: sum("PUBLISHED", "PUBLISHED_ID_PENDING"), attention: sum("UNKNOWN_PUBLISH", "NEEDS_REVIEW", "BLOCKED_AUTH", "MISSED", "FAILED"),
      total: Object.entries(c).filter(([k]) => !["CANCELLED", "DRAFT"].includes(k)).reduce((n, [, v]) => n + v, 0) };
    for (const [k, v] of Object.entries(want)) assert(Number(await page.textContent(id(`stat-${k}`))) === v, `stat ${k} is not ${v}`);
    await page.locator(`${id("dash-upcoming")} a[href^="/drafts/"]`).first().waitFor();
    await page.locator(`${id("dispatcher-health")}[data-state${process.env.DISPATCHER === "off" ? "]:not([data-state=\"running\"])" : "=\"running\"]"}`).waitFor();
    await page.waitForLoadState("networkidle");
    await shot("dashboard");
    console.log(`     ${JSON.stringify(want)}`);
  });

  await step("calendar shows every post of the month on the server's local date", async () => {
    await page.click(id("nav-calendar"));
    await page.waitForURL("**/calendar");
    const api = await monthApi(month);
    await page.locator(id("filter-all"), { hasText: String(api.total) }).waitFor();
    for (const day of new Set(api.items.map((d) => d.schedule.display.local_date))) {
      const cell = page.locator(`${id("calendar-day")}[data-date="${day}"]`);
      const extra = await cell.locator(id("calendar-more")).count() ? Number((await cell.locator(id("calendar-more")).textContent()).match(/\d+/)[0]) : 0;
      const shown = await cell.locator(id("calendar-post")).count();
      const want = api.items.filter((d) => d.schedule.display.local_date === day).length;
      assert(shown + extra === want, `${day}: ${shown}+${extra} shown, API has ${want}`);
    }
    await page.waitForLoadState("networkidle");
    await shot("calendar");
  });

  await step("month navigation, Today and status filters", async () => {
    await page.click('[aria-label="Next month"]');
    const api = await monthApi(next);
    await page.locator(id("filter-all"), { hasText: String(api.total) }).waitFor();
    assert(await page.locator(`${id("calendar-day")}[data-date="${next}-01"]`).count() === 1, "next month's grid");
    await page.waitForLoadState("networkidle");
    await shot("calendar-next");
    await page.click('button:text-is("Today")');
    await page.locator('time[aria-current="date"]').waitFor();
    const now = await monthApi(month);
    await page.locator(id("filter-all"), { hasText: String(now.total) }).waitFor();
    await page.click(id("filter-published"));
    for (const s of await page.locator(id("calendar-post")).evaluateAll((e) => e.map((x) => x.dataset.status))) assert(/^PUBLISHED/.test(s), `filter leaked ${s}`);
    await page.click(id("filter-all"));
  });

  await step("a published post is labelled a simulation and is locked", async () => {
    const pub = (await monthApi(month)).items.find((d) => d.status === "PUBLISHED");
    if (!pub) { console.log("     (none published yet: skipped)"); return; }
    await page.goto(`${BASE}/drafts/${pub.id}`);
    await page.locator(id("locked-note")).waitFor();
    assert(await page.locator('textarea[aria-label="Caption"]').isDisabled(), "caption editable on a published post");
    assert(await page.locator('button:has-text("Save changes"), button:has-text("Reschedule"), button:has-text("Cancel post")').count() === 0, "unsafe control on a published post");
    assert((await page.locator(id("dispatch-state")).textContent()).startsWith("Published in simulation"), "label");
    await page.waitForLoadState("networkidle");
    await shot("published");
  });

  await step("create a post, upload an image, see it verified and previewed, save", async () => {
    await page.click(id("nav-dashboard"));
    await page.click('a:has-text("Create post")');
    await page.fill("#caption", "Smoke test post: a quiet table by the window.\n\n#coffee #demo");
    await page.click(id("create-open"));
    await page.waitForURL(/\/drafts\/[0-9a-f-]{36}$/);
    postId = page.url().split("/").pop();
    await page.selectOption(id("format-select"), "FEED_IMAGE");
    await page.setInputFiles(id("file-input"), path.join(PACK, "demo-slow-morning.jpg"));
    await page.locator(`${id("media-item")}[data-phase="ready"]`).waitFor({ timeout: 60_000 });
    await page.locator(id("unsaved-note")).waitFor();
    await page.locator(`${id("instagram-preview")} img[src*="/preview"]`).waitFor();
    await page.click('button:has-text("Save changes")');
    await page.locator('[role="status"]', { hasText: "Saved as revision" }).waitFor();
    assert(await page.getAttribute(id("media-check"), "data-state") === "complete", "media check");
  });

  await step("schedule it; it appears on the right calendar day", async () => {
    await page.fill('[aria-label="Schedule date"]', `${next}-20`);
    await page.fill('[aria-label="Schedule time"]', "03:30");   // still the previous day in UTC
    await page.check(`${id("destination-confirm")} input`);
    await page.click(`${id("schedule-panel")} button:text-is("Schedule")`);
    await page.locator(`${id("schedule-panel")} [role="status"]`, { hasText: "Scheduled in practice mode. Nothing is sent to Instagram." }).waitFor();
    await page.waitForLoadState("networkidle");
    await shot("composer");
    await page.click(id("nav-calendar"));
    await page.click('[aria-label="Next month"]');
    await cellOf(postId).waitFor();
    assert(await cellOf(postId).getAttribute("data-date") === `${next}-20`, "wrong day");
  });

  await step("changing the display zone moves it to that zone's date", async () => {
    await page.selectOption('[aria-label="Display time zone"]', "UTC");
    await page.locator(`${id("calendar-day")}[data-date="${next}-19"] [data-id="${postId}"]`).waitFor();
    await page.selectOption('[aria-label="Display time zone"]', acme.timezone);
    await page.locator(`${id("calendar-day")}[data-date="${next}-20"] [data-id="${postId}"]`).waitFor();
  });

  await step("reschedule from the calendar drawer; the calendar updates", async () => {
    await page.click(id("filter-pending"));   // cancelled posts of earlier runs would push ours behind "+N more"
    await page.click(`[data-id="${postId}"]`);
    await page.locator(id("post-inspector")).waitFor();
    await page.waitForLoadState("networkidle");
    await shot("inspector");
    await page.fill('[aria-label="Schedule date"]', `${next}-24`);
    await page.fill('[aria-label="Schedule time"]', "10:15");
    await page.check(`${id("destination-confirm")} input`);
    await page.click('button:has-text("Reschedule")');
    await page.locator(`${id("schedule-panel")} [role="status"]`, { hasText: "Rescheduled" }).waitFor();
    await page.locator(`${id("calendar-day")}[data-date="${next}-24"] [data-id="${postId}"]`).waitFor();
    await page.click('button:has-text("Cancel post")');         // leaves no active test post behind
    await page.click('[role="alertdialog"] button:has-text("Yes, cancel it")');
    await page.locator(`${id("schedule-panel")} [role="status"]`, { hasText: "Cancelled" }).waitFor();
    await page.keyboard.press("Escape");
    await page.locator(id("post-inspector")).waitFor({ state: "detached" });
  });

  await step("import: a broken file is refused with its rows named", async () => {
    await page.click(id("nav-imports"));
    await page.setInputFiles(id("csv-input"), path.join(PACK, "campaign-with-errors.csv"));
    const files = fs.readdirSync(PACK).filter((f) => /\.(jpg|mp4)$/.test(f)).map((f) => path.join(PACK, f));
    await page.setInputFiles(id("media-input"), files);
    await page.waitForFunction((n) => document.querySelectorAll('[data-testid="import-files"] li[data-state="ready"]').length === n, files.length, { timeout: 90_000 });
    await page.click(id("preview-btn"));
    await page.locator(id("cannot-commit")).waitFor();
    assert(await page.locator(`${id("preview-row")}[data-outcome="error"]`).count() === 2, "two rejected rows expected");
    await page.waitForLoadState("networkidle");
    await page.waitForFunction((sel) => { const i = document.querySelector(sel); return i && i.complete && i.naturalWidth > 0; }, `${id("preview-row")} img`);
    await shot("import-errors");
  });

  await step("import: the corrected file previews" + (process.env.COMMIT === "no" ? " (commit SKIPPED)" : ", commits once, and never duplicates"), async () => {
    await page.click('button:has-text("Back: add files")');
    await page.setInputFiles(id("csv-input"), path.join(PACK, "campaign.csv"));
    const rows = fs.readFileSync(path.join(PACK, "campaign.csv"), "utf8").trim().split("\r\n").length - 1;
    await page.click(id("preview-btn"));
    await page.locator(id("preview-counts"), { hasText: "0 with errors" }).waitFor();
    const text = await page.textContent(id("preview-counts"));
    const again = text.includes(`${rows} unchanged`);
    assert(again || text.includes(`${rows} to schedule`), text);
    if (process.env.COMMIT !== "no") {
      await page.check(id("confirm-check"));
      await page.click(id("commit-btn"));
      const r = await page.locator(id("receipt-counts")).textContent();
      assert(r.includes(again ? `0 created, ${rows} unchanged` : `${rows} created`), r);
      console.log(`     ${r.trim()}`);
      await shot("import-receipt");
    }
  });

  await step("connected account, schedule list and post list render", async () => {
    await page.click(id("nav-instagram"));
    await page.locator(id("connection-state"), { hasText: "Connected" }).waitFor();
    assert((await page.textContent(id("connected-username"))).includes("(simulated)"), "account not labelled simulated");
    await shot("accounts");
    await page.click(id("nav-schedule"));
    await page.locator(id("schedule-item")).first().waitFor();
    await shot("schedule-list");
    await page.click(id("nav-drafts"));
    await page.locator(`${id("draft-list")} a`).first().waitFor();
    await page.waitForLoadState("networkidle");
    await shot("posts");
  });

  await step("client switch: Birch sees none of Acme's posts or media", async () => {
    await page.goto(`${BASE}/calendar`);
    await page.locator(id("calendar-post")).first().waitFor();
    await chooseClient(BIRCH);
    await page.locator(id("filter-all"), { hasText: "0" }).waitFor();
    assert(await page.locator(id("calendar-post")).count() === 0, "Acme posts visible under Birch");
    const media = (await monthApi(month)).items[0].media[0].asset_id;
    const cross = await get(`/clients/${birch.client_id}/drafts/${postId}`);
    const img = await page.evaluate((u) => fetch(u).then((r) => r.status), `/api/clients/${birch.client_id}/assets/${media}/preview`);
    assert(cross.status === 404 && img === 404, `cross-client: ${cross.status} ${img}`);
    await page.goto(`${BASE}/drafts/${postId}`);
    await page.locator('[role="alert"]', { hasText: "not found for this client" }).waitFor();
    await page.goto(`${BASE}/dashboard`);
    await page.locator(id("stat-total")).waitFor();
    await page.waitForLoadState("networkidle");
    await shot("birch");
    await chooseClient(ACME);
  });

  await step("an expired session asks for sign-in and returns to the same page", async () => {
    await page.goto(`${BASE}/calendar`);
    await page.locator(id("calendar-post")).first().waitFor();
    await ctx.clearCookies();
    await page.click('[aria-label="Next month"]');
    await page.click('button:has-text("sign in again")');
    await page.waitForURL("**/login");
    await page.fill('input[name="email"]', process.env.LOCAL_USER_EMAIL);
    await page.fill('input[name="password"]', process.env.LOCAL_USER_PASSWORD);
    await page.click('button:has-text("Sign in")');
    await page.waitForURL("**/calendar");
  });

  await step("narrow screen has no sideways page scroll; sign-out works", async () => {
    await page.setViewportSize({ width: 390, height: 844 });
    for (const p of ["/dashboard", "/calendar", "/drafts", `/drafts/${postId}`, "/imports", "/settings/instagram"]) {
      await page.goto(BASE + p);
      await page.waitForLoadState("networkidle");
      const over = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      assert(over <= 1, `${p} overflows by ${over}px`);
    }
    await page.goto(`${BASE}/dashboard`);
    await page.locator(id("stat-total")).waitFor();
    await shot("mobile");
    await page.click(id("open-nav"));
    await page.click(`${id("nav-drawer")} button:has-text("Sign out")`);
    await page.waitForURL("**/login");
  });

  assert(problems.length === 0, problems.join("; "));
  console.log("DEMO UI PASS");
} catch (e) {
  console.error(`FAIL at step "${current}" (${new URL(page.url()).pathname}): ${e.message.split("\n").slice(0, 3).join(" ")}`);
  if (problems.length) console.error(problems.join("\n"));
  await shot("fail");
  process.exitCode = 1;
} finally {
  await browser.close();
}
