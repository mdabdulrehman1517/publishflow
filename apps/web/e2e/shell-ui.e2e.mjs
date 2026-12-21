// Real-browser regression test of what every page shares: theme, sidebar, menus, sign-in form, failure states.
//   WEB_URL=http://localhost:3100 CHANNEL=chrome node shell-ui.e2e.mjs
// Read-only: it signs in and switches client, and creates, schedules and publishes nothing. API failures and the
// viewer role are simulated in the browser (route mocks). Credentials come from the environment, never printed.
import { chromium } from "playwright";

const BASE = process.env.WEB_URL ?? "http://localhost:3100";
const id = (t) => `[data-testid="${t}"]`;
const assert = (c, m) => { if (!c) throw new Error(m); };
const json = (status, body) => ({ status, contentType: "application/json", body: JSON.stringify(body) });
const failure = (status, code, message) => json(status, { error: { code, message } });

const browser = await chromium.launch({ channel: process.env.CHANNEL });
const context = async (options = {}) => {
  const c = await browser.newContext({ viewport: { width: 1440, height: 900 }, colorScheme: "light", ...options });
  c.setDefaultTimeout(15_000);
  return c;
};
const open = async (ctx, path, prepare) => {
  const page = await ctx.newPage();
  await prepare?.(page);
  await page.goto(BASE + path);
  await page.waitForLoadState("networkidle").catch(() => undefined);
  return page;
};
const look = (page) => page.evaluate(() => ({
  attr: document.documentElement.getAttribute("data-theme"), background: getComputedStyle(document.body).backgroundColor,
  stored: localStorage.getItem("pf-theme"), scheme: getComputedStyle(document.documentElement).colorScheme,
}));
const focused = (page) => page.evaluate(() => document.activeElement?.dataset.testid ?? document.activeElement?.id);

let failed = 0;
async function step(name, fn) {
  const t0 = Date.now();
  try { await fn(); console.log(`ok   ${name} (${Date.now() - t0} ms)`); }
  catch (e) { failed++; console.log(`FAIL ${name}: ${e.message.split("\n")[0]}`); }
}

let session;
await step("sign-in form: show password, one request per attempt, error announced, text kept", async () => {
  const ctx = await context();
  let attempts = 0;
  const page = await open(ctx, "/login", (p) => p.route("**/api/auth/login", async (r) => {
    attempts++;
    await new Promise((z) => setTimeout(z, 500));
    await r.fulfill(failure(401, "invalid_credentials", "Email or password is not correct."));
  }));
  const password = page.locator('input[name="password"]');
  await page.fill('input[name="email"]', "someone@example.test");
  await password.fill("wrong-password-000");
  await page.click(id("toggle-password"));
  assert(await password.getAttribute("type") === "text", "the password is not shown");
  await page.click(id("toggle-password"));
  assert(await password.getAttribute("type") === "password", "the password is not hidden again");
  await password.focus();
  for (let i = 0; i < 3; i++) await page.keyboard.press("Enter");
  assert(await page.locator('button:has-text("Signing in")').isDisabled(), "the button is not disabled while busy");
  await page.locator('main [role="alert"]').waitFor();
  assert(attempts === 1, `${attempts} requests were sent`);
  assert(await page.inputValue('input[name="email"]') === "someone@example.test", "the email was lost");

  await page.unroute("**/api/auth/login");
  await page.fill('input[name="email"]', process.env.LOCAL_USER_EMAIL);
  await password.fill(process.env.LOCAL_USER_PASSWORD);
  await page.click('button:has-text("Sign in")');
  await page.waitForURL("**/dashboard");
  session = await ctx.storageState();
  await ctx.close();
});
if (!session) { await browser.close(); console.log("SHELL UI FAIL"); process.exit(1); }

await step("theme: follows the system live, an explicit choice wins, no flash after a reload, no hydration error", async () => {
  const ctx = await context({ storageState: session });
  const errors = [];
  const page = await open(ctx, "/settings/preferences", (p) => {
    p.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
    p.on("pageerror", (e) => errors.push(e.message));
  });
  const light = await look(page);
  await page.emulateMedia({ colorScheme: "dark" });
  await page.waitForTimeout(250);
  const dark = await look(page);
  assert(dark.attr === null && dark.background !== light.background, "the system change was not followed");
  await page.check(id("pref-theme-light"));
  const forced = await look(page);
  assert(forced.background === light.background && forced.stored === "light" && forced.scheme === "light", "Light did not override a dark system");
  await page.check(id("pref-theme-dark"));
  await page.emulateMedia({ colorScheme: "light" });
  await page.addInitScript(() => {
    const seen = (window.__frames = []);
    const record = () => {
      if (document.body) seen.push(`${document.documentElement.getAttribute("data-theme")} ${getComputedStyle(document.body).backgroundColor}`);
      if (seen.length < 60) requestAnimationFrame(record);
    };
    requestAnimationFrame(record);
  });
  await page.reload();
  await page.waitForTimeout(1200);
  const frames = [...new Set(await page.evaluate(() => window.__frames))];
  assert(frames.length === 1 && frames[0] === `dark ${dark.background}`, `frames after a reload: ${frames.join(", ")}`);
  const second = await open(ctx, "/dashboard");
  await second.click(id("theme-menu"));
  await second.click(id("theme-system"));
  await page.waitForTimeout(300);
  const synced = await look(page);
  assert(synced.attr === null && synced.stored === null, "the other tab did not follow");
  assert(errors.length === 0, errors.join(" | "));
  await ctx.close();
});

await step("theme: still works when the browser blocks storage", async () => {
  const ctx = await context({ storageState: session });
  await ctx.addInitScript(() => Object.defineProperty(window, "localStorage", { get() { throw new Error("blocked"); } }));
  const errors = [];
  const page = await open(ctx, "/dashboard", (p) => p.on("pageerror", (e) => errors.push(e.message)));
  await page.click(id("theme-menu"));
  await page.click(id("theme-dark"));
  assert(await page.getAttribute("html", "data-theme") === "dark", "the theme did not change");
  assert(errors.length === 0, errors.join(" | "));
  await ctx.close();
});

await step("keyboard: skip link first; the theme menu moves with arrows and gives focus back", async () => {
  const ctx = await context({ storageState: session });
  const page = await open(ctx, "/dashboard");
  await page.keyboard.press("Tab");
  await page.keyboard.press("Enter");
  assert(await focused(page) === "main", "the skip link does not lead to the content");
  await page.focus(id("theme-menu"));
  await page.keyboard.press("Enter");
  await page.locator('[role="menu"]').waitFor();
  await page.keyboard.press("ArrowDown");
  assert(await page.evaluate(() => document.activeElement?.getAttribute("role")) === "menuitemradio", "arrows do not move in the menu");
  await page.keyboard.press("Escape");
  assert(await page.locator('[role="menu"]').count() === 0 && await focused(page) === "theme-menu", "Escape does not close the menu");
  await ctx.close();
});

await step("sidebar: marks the page, collapses to named icons, stays collapsed", async () => {
  const ctx = await context({ storageState: session });
  const page = await open(ctx, "/calendar");
  const width = () => page.locator("aside").evaluate((e) => e.getBoundingClientRect().width);
  assert(await page.getAttribute(`aside ${id("nav-calendar")}`, "aria-current") === "page", "the current page is not marked");
  const wide = await width();
  await page.click(id("nav-toggle"));
  assert(wide > 200 && await width() < 80, "the sidebar did not collapse");
  assert(await page.getByRole("link", { name: "Posts and drafts" }).count() === 1, "a collapsed link lost its name");
  await page.reload();
  await page.locator("aside").waitFor();
  assert(await width() < 80, "the choice was not kept");
  await ctx.close();
});

await step("phone: one navigation, a drawer that keeps focus, closes on Escape and after a choice", async () => {
  const ctx = await context({ storageState: session, viewport: { width: 390, height: 844 }, hasTouch: true });
  const page = await open(ctx, "/dashboard");
  assert(await page.locator("aside").count() === 0, "the desktop sidebar is on the page as well");
  await page.click(id("open-nav"));
  await page.locator(id("nav-drawer")).waitFor();
  for (let i = 0; i < 16; i++) {
    await page.keyboard.press("Tab");
    assert(await page.evaluate(() => document.activeElement === document.body || !!document.activeElement?.closest("dialog")), "focus left the drawer");
  }
  await page.keyboard.press("Escape");
  await page.locator(id("nav-drawer")).waitFor({ state: "detached" });
  assert(await focused(page) === "open-nav", "focus did not return to the menu button");
  await page.click(id("open-nav"));
  await page.click(`${id("nav-drawer")} ${id("nav-drafts")}`);
  await page.waitForURL("**/drafts");
  await page.locator(id("nav-drawer")).waitFor({ state: "detached" });
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.locator("aside").waitFor();
  await ctx.close();
});

await step("no page scrolls sideways, from 360 to 1920 pixels", async () => {
  const ctx = await context({ storageState: session });
  const page = await open(ctx, "/dashboard");
  const wide = [];
  for (const path of ["/dashboard", "/calendar?view=month", "/calendar?view=week", "/calendar?view=agenda", "/drafts", "/schedule", "/imports", "/settings/instagram", "/settings/team", "/settings/preferences"]) {
    await page.setViewportSize({ width: 360, height: 800 });
    await page.goto(BASE + path);
    await page.waitForLoadState("networkidle").catch(() => undefined);
    for (const width of [360, 390, 430, 768, 1024, 1280, 1366, 1440, 1920]) {
      await page.setViewportSize({ width, height: 900 });
      await page.waitForTimeout(120);
      const over = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      if (over > 0) wide.push(`${path} at ${width}: ${over}px`);
    }
  }
  assert(wide.length === 0, wide.join("; "));
  await ctx.close();
});

await step("a failed request says so, offers another try and recovers; it is never shown as an empty list", async () => {
  const ctx = await context({ storageState: session });
  let broken = true;
  const page = await open(ctx, "/drafts", (p) => p.route(/\/api\/clients\/[^/]+\/drafts\?/, (r) => (broken ? r.fulfill(failure(500, "internal_error", "Something went wrong.")) : r.continue())));
  const alert = page.locator('main [role="alert"]').first();
  await alert.waitFor();
  assert(await page.locator(`main a[href^="/drafts/"]`).count() === 0, "posts are listed");
  broken = false;
  await alert.getByRole("button").first().click();
  await page.locator(`main a[href^="/drafts/"]`).first().waitFor();
  await ctx.close();
});

await step("a viewer is offered no action that changes anything", async () => {
  const ctx = await context({ storageState: session });
  // Only the wording and the controls are under test: the server refuses these actions by itself.
  await ctx.route("**/api/auth/session", async (r) => {
    const answer = await r.fetch();
    const body = await answer.json();
    body.memberships = body.memberships.map((m) => ({ ...m, role: "viewer" }));
    await r.fulfill({ response: answer, json: body });
  });
  const page = await open(ctx, "/drafts");
  const first = page.locator(`main a[href^="/drafts/"]`).first();
  await first.waitFor();
  assert(await page.locator("#caption").count() === 0, "a viewer can start a post");
  await first.click();
  await page.locator(id("locked-note")).waitFor();
  assert(await page.locator('button:has-text("Save changes")').count() === 0, "a viewer can save");
  assert(await page.getByRole("textbox", { name: "Caption" }).isDisabled(), "a viewer can type in the caption");
  await ctx.close();
});

await step("switching client replaces everything on the page", async () => {
  const ctx = await context({ storageState: session });
  const page = await open(ctx, "/dashboard");
  const select = page.locator(id("client-select"));
  const names = await select.locator("option").allTextContents();
  const before = await select.locator("option:checked").textContent();
  assert(names.length > 1, "this user has only one client");
  const links = () => page.locator(`main a[href^="/drafts/"]`).evaluateAll((all) => all.map((a) => a.getAttribute("href")));
  await page.locator(`main a[href^="/drafts/"]`).first().waitFor().catch(() => undefined);
  const mine = await links();
  const other = names.find((n) => n !== before);
  await select.selectOption({ label: other });
  await page.locator(id("signed-in-client"), { hasText: other }).waitFor();
  await page.waitForLoadState("networkidle").catch(() => undefined);
  const theirs = await links();
  assert(!mine.some((href) => theirs.includes(href)), "a post of the previous client is still shown");
  await select.selectOption({ label: before });
  await page.locator(id("signed-in-client"), { hasText: before }).waitFor();
  await ctx.close();
});

await browser.close();
console.log(failed ? `SHELL UI FAIL (${failed})` : "SHELL UI PASS");
process.exit(failed ? 1 : 0);
