// Browser check of the Prompt 3 media demo (T3-17). Run via scripts/e2e-media.sh against the ISOLATED
// flipos-e2e stack (never the development stack).
//   node media-ui.e2e.mjs demo   -> full demo; writes /out/state.json (draft id, asset order, preview digests)
//   node media-ui.e2e.mjs check  -> after a stack restart: fresh browser, same draft, same order and bytes
// Credentials come from the environment and are never printed. Fixtures are synthetic (/fixtures).
import { chromium } from "playwright";
import { readFileSync, writeFileSync } from "node:fs";

const BASE = "http://localhost:3000";
const [phase] = process.argv.slice(2);
const CAPTION = "[e2e-media] carousel demo";
const fail = (m) => { console.error("FAIL:", m); process.exit(1); };
const step = (m) => console.log("ok:", m);
const fx = (n) => `/fixtures/${n}`;

async function signIn(page) {
  await page.goto(`${BASE}/drafts`);
  await page.waitForURL("**/login");
  await page.fill('input[name="email"]', process.env.LOCAL_USER_EMAIL);
  await page.fill('input[name="password"]', process.env.LOCAL_USER_PASSWORD);
  await page.click('button:has-text("Sign in")');
  await page.waitForURL("**/drafts");
  const badge = await page.textContent('[data-testid="mode-badge"]');
  if (!badge?.includes("publishing disabled")) fail("publishing-disabled badge missing");
}

async function chooseClient(page, word) {
  const label = await page.$$eval('[data-testid="client-select"] option', (os, w) => os.map((o) => o.textContent).find((t) => t.includes(w)), word);
  if (!label) fail(`no client named like ${word}`);
  const current = await page.$eval('[data-testid="client-select"]', (s) => s.selectedOptions[0].textContent);
  if (current !== label) {
    await page.selectOption('[data-testid="client-select"]', { label });
    await page.waitForURL("**/drafts");
  }
  await page.locator('[data-testid="signed-in-client"]', { hasText: label }).waitFor();
  return label;
}

const items = (page) => page.$$eval('[data-testid="media-item"]', (els) => els.map((e) => ({
  name: e.querySelector("p.truncate")?.textContent?.replace(/^\d+\.\s*/, "").trim(), phase: e.dataset.phase,
})));

async function waitPhases(page, want, timeout = 60000) {
  await page.waitForFunction((w) => {
    const ps = [...document.querySelectorAll('[data-testid="media-item"]')].map((e) => e.dataset.phase);
    return ps.length === w.length && ps.every((p, i) => p === w[i]);
  }, want, { timeout });
}

// Browser-side helpers (same-origin fetch with the session cookie)
const inPage = {
  session: () => fetch("/api/auth/session").then((r) => r.json()),
  digest: async (url) => {
    const r = await fetch(url);
    const b = await r.arrayBuffer();
    const h = await crypto.subtle.digest("SHA-256", b);
    return { status: r.status, size: b.byteLength, sha: [...new Uint8Array(h)].map((x) => x.toString(16).padStart(2, "0")).join("") };
  },
  range: async (url) => {
    const r = await fetch(url, { headers: { Range: "bytes=0-99" } });
    return { status: r.status, len: (await r.arrayBuffer()).byteLength, cr: r.headers.get("content-range"), cc: r.headers.get("cache-control") };
  },
};

async function draftJson(page, cid, id) {
  return page.evaluate(([c, d]) => fetch(`/api/clients/${c}/drafts/${d}`).then((r) => r.json()), [cid, id]);
}

async function previews(page, cid, media) {
  const out = [];
  for (const m of media) out.push(await page.evaluate(inPage.digest, `/api/clients/${cid}/assets/${m.asset_id}/preview`));
  return out;
}

const browser = await chromium.launch();
try {
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  await signIn(page);
  const sess = await page.evaluate(inPage.session);
  const acme = sess.memberships.find((m) => m.name.includes("Acme"));
  const birch = sess.memberships.find((m) => m.name.includes("Birch"));
  if (!acme || !birch) fail("expected Acme and Birch memberships");

  if (phase === "demo") {
    await chooseClient(page, "Acme");
    step("signed in, Acme selected, publishing-disabled badge shown");
    await page.fill("#caption", CAPTION);
    await page.click('button:has-text("Save draft")');
    const link = page.locator('[data-testid="draft-list"] a', { hasText: CAPTION }).first();
    await link.waitFor();
    await link.click();
    await page.waitForURL("**/drafts/*");
    const draftId = page.url().split("/").pop();
    step(`draft created ${draftId}`);

    await page.selectOption('[data-testid="format-select"]', "CAROUSEL");
    // Slow the network so transfer progress is observable (bytes actually sent, from XHR upload events).
    const cdp = await ctx.newCDPSession(page);
    await cdp.send("Network.enable");
    await cdp.send("Network.emulateNetworkConditions", { offline: false, latency: 20, downloadThroughput: -1, uploadThroughput: 400 * 1024 });
    const seen = new Set();
    const watch = setInterval(async () => {
      try {
        for (const t of await page.$$eval('[data-testid="media-phase"]', (els) => els.map((e) => e.textContent))) seen.add(t);
      } catch { /* navigation */ }
    }, 100);
    await page.setInputFiles('[data-testid="file-input"]', [fx("photo.jpg"), fx("clip.mp4")]);
    await waitPhases(page, ["ready", "ready"], 90000);
    clearInterval(watch);
    await cdp.send("Network.emulateNetworkConditions", { offline: false, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });
    const progress = [...seen].filter((t) => /Uploading \d+%/.test(t));
    const midway = progress.filter((t) => { const n = +t.match(/(\d+)%/)[1]; return n > 0 && n < 99; });
    if (!midway.length) fail("no intermediate transfer progress observed: " + [...seen].join(" | "));
    if (![...seen].some((t) => t?.startsWith("Checking"))) fail("verification state never shown");
    if ([...seen].some((t) => /100%/.test(t))) fail("100% was displayed");
    step(`progress observed (${midway.slice(0, 4).join(", ")}…), then "Checking the file…", then Verified`);

    // Renamed PNG: useful error, draft and other files intact.
    await page.setInputFiles('[data-testid="file-input"]', [fx("renamed-png.jpg")]);
    await waitPhases(page, ["ready", "ready", "rejected"]);
    const err = await page.textContent('[data-testid="media-item"]:nth-child(3) [data-testid="media-error"]');
    if (!err.includes("PNG") || !err.includes(".png")) fail("renamed PNG error not useful: " + err);
    if ((await page.inputValue('textarea[aria-label="Caption"]')) !== CAPTION) fail("caption changed");
    step(`renamed PNG rejected: "${err.trim().slice(0, 90)}…"`);
    await page.click('button[aria-label="Remove renamed-png.jpg"]');

    // A real PNG is converted to JPEG, visibly.
    await page.setInputFiles('[data-testid="file-input"]', [fx("logo.png")]);
    await waitPhases(page, ["ready", "ready", "ready"]);
    await page.locator('[data-testid="converted-badge"]').waitFor();
    step("PNG accepted and shown as 'Converted from PNG to JPEG'");

    // Accessible reorder: move the video to the front, then save.
    await page.click('button[aria-label="Move clip.mp4 up"]');
    const order = (await items(page)).map((i) => i.name);
    if (order.join() !== "clip.mp4,photo.jpg,logo.png") fail("reorder failed: " + order);
    const announce = await page.textContent('[data-testid="media-announce"]');
    if (!announce.includes("position 1")) fail("reorder not announced");
    await page.click('button:has-text("Save changes")');
    await page.locator('[role="status"]', { hasText: "Saved as revision" }).waitFor();
    const state = await page.getAttribute('[data-testid="media-check"]', "data-state");
    if (state !== "complete") fail("media check after save: " + state);
    step(`saved carousel in order ${order.join(" → ")} (media check: complete)`);

    // Reload: same order and bytes.
    await page.reload();
    await waitPhases(page, ["ready", "ready", "ready"]);
    if ((await items(page)).map((i) => i.name).join() !== order.join()) fail("order changed after reload");
    const d = await draftJson(page, acme.client_id, draftId);
    if (d.status !== "DRAFT" || d.format !== "CAROUSEL") fail("draft state wrong after reload");
    const digests = await previews(page, acme.client_id, d.media);
    if (digests.some((x) => x.status !== 200)) fail("preview failed");
    step(`reload: same order; previews ${digests.map((x) => x.sha.slice(0, 12)).join(", ")}`);

    const rng = await page.evaluate(inPage.range, `/api/clients/${acme.client_id}/assets/${d.media[0].asset_id}/preview`);
    if (rng.status !== 206 || rng.len !== 100 || !rng.cc.startsWith("private")) fail("range via web origin: " + JSON.stringify(rng));
    step(`Range through the web origin: 206, ${rng.cr}, ${rng.cc}`);

    // Large body through the Next.js proxy (30 MB), then cancel it. Never completed or verified.
    const big = await page.evaluate(async ([cid, csrf]) => {
      const size = 30 * 1024 * 1024;
      const h = { "Content-Type": "application/json", "X-CSRF-Token": csrf };
      const up = await (await fetch(`/api/clients/${cid}/media/uploads`, { method: "POST", headers: h,
        body: JSON.stringify({ filename: "big.mp4", content_type: "video/mp4", size, purpose: "REEL" }) })).json();
      const u = new URL(up.put.url);
      const r = await fetch(u.pathname + u.search, { method: "PUT", headers: up.put.headers, body: new Uint8Array(size) });
      const body = await r.json();
      await fetch(`/api/clients/${cid}/media/uploads/${up.upload_id}/cancel`, { method: "POST", headers: h });
      return { status: r.status, received: body.received_bytes, size };
    }, [acme.client_id, sess.csrf_token]);
    if (big.status !== 200 || big.received !== big.size) fail("30 MB PUT through the web proxy: " + JSON.stringify(big));
    step("30 MB PUT streamed through the web origin proxy (then cancelled)");

    // Caption-only draft still works (no media, no destination), in Birch.
    await chooseClient(page, "Birch");
    await page.fill("#caption", "[e2e-media] caption only");
    await page.click('button:has-text("Save draft")');
    await page.locator('[data-testid="draft-list"] a', { hasText: "[e2e-media] caption only" }).first().waitFor();
    step("Birch: caption-only draft saved");

    // Acme's draft and assets are not reachable through Birch.
    await page.goto(`${BASE}/drafts/${draftId}`);
    await page.locator('[role="alert"]', { hasText: "not found for this client" }).waitFor();
    const s2 = await page.evaluate(inPage.session);
    const cross = await page.evaluate(async ([b, a, csrf]) => {
      const pv = await fetch(`/api/clients/${b}/assets/${a}/preview`);
      const meta = await fetch(`/api/clients/${b}/assets/${a}`);
      const att = await fetch(`/api/clients/${b}/drafts`, { method: "POST", headers: {
        "Content-Type": "application/json", "X-CSRF-Token": csrf, "Idempotency-Key": crypto.randomUUID() },
        body: JSON.stringify({ caption: "x", format: "FEED_IMAGE", media: [a] }) });
      return { preview: pv.status, meta: meta.status, attach: att.status, code: (await att.json()).error?.fields?.[0]?.code };
    }, [birch.client_id, d.media[1].asset_id, s2.csrf_token]);
    if (cross.preview !== 404 || cross.meta !== 404 || cross.attach !== 422 || cross.code !== "asset_unavailable") fail("cross-client: " + JSON.stringify(cross));
    step(`Birch cannot see Acme media: preview ${cross.preview}, metadata ${cross.meta}, attach ${cross.attach} ${cross.code}`);

    writeFileSync("/out/state.json", JSON.stringify({ draftId, order, assets: d.media.map((m) => m.asset_id), digests }));
    console.log("DEMO PASS");
  } else if (phase === "check") {
    const st = JSON.parse(readFileSync("/out/state.json", "utf8"));
    await chooseClient(page, "Acme");
    await page.goto(`${BASE}/drafts/${st.draftId}`);
    await waitPhases(page, ["ready", "ready", "ready"]);
    const order = (await items(page)).map((i) => i.name);
    if (order.join() !== st.order.join()) fail("order changed after restart: " + order);
    const d = await draftJson(page, acme.client_id, st.draftId);
    if (d.media.map((m) => m.asset_id).join() !== st.assets.join()) fail("asset ids changed after restart");
    const digests = await previews(page, acme.client_id, d.media);
    if (digests.map((x) => x.sha).join() !== st.digests.map((x) => x.sha).join()) fail("preview bytes changed after restart");
    if ((await page.inputValue('textarea[aria-label="Caption"]')) !== CAPTION) fail("caption changed after restart");
    step(`after restart: same draft ${st.draftId}, order ${order.join(" → ")}, identical preview bytes`);
    console.log("CHECK PASS");
  } else {
    fail("usage: demo | check");
  }
} finally {
  await browser.close();
}
