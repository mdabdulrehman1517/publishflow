"""Synthetic content for the local product demo (scripts/demo.sh). DEV TOOL ONLY: runs inside the api
container of the isolated "flipos-demo" project and uses the public HTTP API exactly like the browser does
(uploads, import preview, import commit, draft, schedule). Never imported by the application.

  seed   connect the simulated account, import the December/January campaign, leave a few drafts, and
         schedule three posts a few minutes ahead so the LOCAL simulator publishes them
  soon   schedule one more post about six minutes ahead (for showing a publication live)
  pack   write a tar of next month's import files (CSV, a CSV with one mistake, media) to stdout

Every image is drawn here and carries a visible "DEMO" tag; every imported row has a "demo-" external id.
"""

from __future__ import annotations

import csv
import io
import math
import subprocess
import sys
import tarfile
import tempfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFont
from publish_demo import _connect, _h, _session, _upload

TZ = "Asia/Kolkata"
HEADER = ["external_id", "format", "asset_names", "caption", "hashtags", "local_date", "local_time", "timezone", "utc_offset"]
CREAM, INK = (252, 244, 230), (52, 34, 28)

# name -> (background, accent, object, headline, tall)
ART: dict[str, tuple] = {
    "holiday-blend": ((143, 45, 48), (244, 194, 107), "bag", "Holiday\nBlend", False),
    "gift-box": ((28, 74, 66), (236, 160, 96), "gift", "Gifts for\ncoffee people", False),
    "slow-morning": ((233, 196, 158), (176, 82, 50), "cup", "Slow\nmornings", False),
    "single-origin": ((60, 52, 92), (240, 150, 110), "beans", "Meet the\norigin", False),
    "brew-1": ((226, 220, 204), (62, 110, 98), "beans", "1. Grind\nmedium", False),
    "brew-2": ((206, 220, 212), (62, 110, 98), "dripper", "2. Bloom\n30 seconds", False),
    "brew-3": ((188, 212, 204), (62, 110, 98), "cup", "3. Pour\nand enjoy", False),
    "new-year": ((30, 42, 78), (250, 206, 110), "cup", "New year,\nfresh cup", False),
    "winter-roast": ((112, 148, 176), (250, 240, 222), "bag", "Winter\nRoast", False),
    "tasting": ((214, 122, 82), (255, 232, 190), "cup", "Tasting\nnight", False),
    "behind-bar": ((74, 56, 48), (232, 184, 120), "dripper", "Behind\nthe bar", False),
    "subscribe": ((240, 208, 120), (120, 56, 44), "gift", "Coffee,\ndelivered", False),
    "story-hours": ((143, 45, 48), (244, 194, 107), "cup", "Holiday\nhours", True),
    "story-poll": ((28, 74, 66), (240, 200, 130), "beans", "Light or\ndark?", True),
    "reel-pour": ((60, 40, 34), (236, 180, 110), "dripper", "The perfect\npour", True),
}


def _font(size: int):
    return ImageFont.load_default(size=size)


def _bean(im: Image.Image, cx: float, cy: float, r: float, angle: float, color) -> None:
    n = int(r * 2.6)
    b = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    d = ImageDraw.Draw(b)
    d.ellipse([n * .12, n * .26, n * .88, n * .74], fill=(*color, 255))
    d.arc([n * .1, n * .3, n * .55, n * .62], 20, 100, fill=(0, 0, 0, 110), width=max(3, int(r * .09)))
    d.arc([n * .45, n * .38, n * .9, n * .7], 200, 280, fill=(0, 0, 0, 110), width=max(3, int(r * .09)))
    b = b.rotate(angle, resample=Image.BICUBIC)
    im.paste(b, (int(cx - n / 2), int(cy - n / 2)), b)


def _object(im: Image.Image, kind: str, cx: int, cy: int, a, bg) -> None:
    d = ImageDraw.Draw(im)
    if kind == "cup":
        d.ellipse([cx - 270, cy + 150, cx + 270, cy + 230], fill=INK)
        d.arc([cx + 120, cy - 70, cx + 280, cy + 90], 270, 100, fill=CREAM, width=36)
        d.rounded_rectangle([cx - 200, cy - 120, cx + 200, cy + 190], 90, fill=CREAM)
        d.ellipse([cx - 200, cy - 165, cx + 200, cy - 65], fill=CREAM)
        d.ellipse([cx - 172, cy - 150, cx + 172, cy - 80], fill=(104, 62, 42))
        for i in (-80, 0, 80):
            pts = [(cx + i + 18 * math.sin(t / 5), cy - 200 - t * 4) for t in range(30)]
            d.line(pts, fill=a, width=12, joint="curve")
    elif kind == "bag":
        d.polygon([(cx - 190, cy - 220), (cx + 190, cy - 220), (cx + 215, cy + 230), (cx - 215, cy + 230)], fill=CREAM)
        d.rectangle([cx - 190, cy - 250, cx + 190, cy - 195], fill=INK)
        d.rounded_rectangle([cx - 135, cy - 95, cx + 135, cy + 130], 26, fill=a)
        _bean(im, cx, cy + 18, 72, 35, INK)
    elif kind == "beans":
        for i, (x, y, r, t) in enumerate([(-190, 70, 105, 20), (0, -90, 125, 65), (185, 60, 110, -35), (-15, 150, 95, 5),
                                          (-245, -140, 70, 110), (240, -150, 74, 15)]):
            _bean(im, cx + x, cy + y, r, t, INK if i % 2 else a)
    elif kind == "gift":
        d.rounded_rectangle([cx - 230, cy - 110, cx + 230, cy + 220], 18, fill=CREAM)
        d.rounded_rectangle([cx - 255, cy - 180, cx + 255, cy - 80], 18, fill=a)
        d.rectangle([cx - 32, cy - 180, cx + 32, cy + 220], fill=INK)
        d.ellipse([cx - 150, cy - 270, cx - 5, cy - 165], outline=INK, width=26)
        d.ellipse([cx + 5, cy - 270, cx + 150, cy - 165], outline=INK, width=26)
    elif kind == "dripper":
        d.polygon([(cx - 210, cy - 200), (cx + 210, cy - 200), (cx + 60, cy + 10), (cx - 60, cy + 10)], fill=CREAM)
        d.ellipse([cx - 210, cy - 235, cx + 210, cy - 165], fill=(104, 62, 42))
        d.rounded_rectangle([cx - 130, cy + 10, cx + 130, cy + 40], 14, fill=INK)
        d.line([(cx, cy + 40), (cx, cy + 110)], fill=a, width=14)
        d.rounded_rectangle([cx - 165, cy + 90, cx + 165, cy + 240], 50, outline=CREAM, width=18)
        d.rounded_rectangle([cx - 142, cy + 165, cx + 142, cy + 220], 34, fill=a)


def art(name: str) -> bytes:
    bg, accent, kind, headline, tall = ART[name]
    w, h = 1080, 1920 if tall else 1080
    im = Image.new("RGB", (w, h), bg)
    d = ImageDraw.Draw(im)
    cy = 1220 if tall else 700
    soft = tuple(int(c + (255 - c) * .14) for c in bg)
    d.ellipse([540 - 400, cy - 400, 540 + 400, cy + 400], fill=soft)
    _object(im, kind, 540, cy, accent, bg)
    text = CREAM if sum(bg) < 420 else INK
    d.multiline_text((72, 260 if tall else 64), headline, font=_font(132 if tall else 104), fill=text, spacing=8)
    d.rounded_rectangle([w - 190, h - 96, w - 40, h - 40], 28, fill=CREAM)
    d.text((w - 115, h - 68), "DEMO", font=_font(34), fill=INK, anchor="mm")
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def reel(name: str) -> bytes:
    """Four seconds of the poster with a slow zoom and a silent audio track."""
    with tempfile.TemporaryDirectory() as t:
        src, out = Path(t) / "p.jpg", Path(t) / "v.mp4"
        src.write_bytes(art(name))
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(src), "-f", "lavfi", "-t", "4", "-i",
                        "anullsrc=r=44100:cl=stereo", "-filter_complex",
                        "[0:v]zoompan=z='1+0.0015*on':x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2':d=120:s=720x1280:fps=30[v]",
                        "-map", "[v]", "-map", "1:a", "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-shortest", "-movflags", "+faststart", str(out)], check=True, timeout=180)
        return out.read_bytes()


def media(filename: str) -> tuple[bytes, str]:
    name = filename.removeprefix("demo-").rsplit(".", 1)[0]
    return (reel(name), "video/mp4") if filename.endswith(".mp4") else (art(name), "image/jpeg")


IMG = "demo-{}.jpg".format
BREW = "|".join(IMG(f"brew-{i}") for i in (1, 2, 3))
REEL = "demo-reel-pour.mp4"
# (day offset from the campaign's first day, time, format, media, caption, hashtags)
PLAN = [
    (0, "09:00", "IMAGE", IMG("holiday-blend"), "Our Holiday Blend is back. Notes of orange peel, clove and dark chocolate, roasted this week.", "#holidayblend #freshroast"),
    (1, "08:30", "IMAGE", IMG("slow-morning"), "No alarms, no rush. What does your slow morning look like?", "#slowmorning #coffeetime"),
    (1, "12:00", "STORIES", IMG("story-hours"), "", ""),
    (1, "15:00", "IMAGE", IMG("gift-box"), "Last call for gift boxes. Order by 5 PM for pickup before the holiday.", "#coffeegifts #shoplocal"),
    (1, "18:30", "REELS", REEL, "One kettle, one steady hand. Watch the perfect pour.", "#pourover #barista"),
    (3, "10:00", "IMAGE", IMG("behind-bar"), "Meet the people behind the bar. Thank you for a wonderful year together.", "#behindthebar #team"),
    (5, "09:00", "CAROUSEL", BREW, "Three steps to a better pour over. Save this one for the weekend.", "#brewguide #pourover"),
    (7, "11:00", "IMAGE", IMG("single-origin"), "Meet the origin: a washed lot with jasmine, apricot and honey.", "#singleorigin #specialtycoffee"),
    (9, "17:00", "IMAGE", IMG("new-year"), "One more cup before midnight. Happy New Year from all of us.", "#newyear #coffee"),
    (11, "09:30", "IMAGE", IMG("slow-morning"), "First weekend of the year. Doors open at 8, the kettle is already on.", "#weekend #coffeeshop"),
    (14, "09:00", "IMAGE", IMG("winter-roast"), "New on the shelf: Winter Roast. Cocoa, toasted hazelnut, a long finish.", "#winterroast #newin"),
    (16, "12:30", "CAROUSEL", BREW, "New brewer at home? Start here: grind, bloom, pour.", "#brewguide #homebarista"),
    (18, "18:00", "IMAGE", IMG("tasting"), "Tasting night is back. Six coffees, one long table, twelve seats.", "#tastingnight #community"),
    (18, "12:00", "STORIES", IMG("story-poll"), "", ""),
    (21, "08:00", "REELS", REEL, "Bloom, spiral, breathe. The pour that starts our day.", "#pourover #reels"),
    (23, "10:00", "IMAGE", IMG("subscribe"), "Never run out again. Fresh beans at your door every two weeks.", "#coffeesubscription #freshroast"),
    (25, "09:00", "IMAGE", IMG("single-origin"), "Light, floral and gone by the end of the month. Last bags of our single origin.", "#singleorigin #lastchance"),
    (28, "15:30", "IMAGE", IMG("behind-bar"), "Ask a barista: what should I order if I usually drink lattes?", "#askabarista #coffeetalk"),
    (31, "09:00", "IMAGE", IMG("winter-roast"), "Snow outside, Winter Roast inside. Bring your own mug and get a refill on us.", "#winterroast #refill"),
    (35, "17:30", "CAROUSEL", "|".join([IMG("tasting"), IMG("single-origin"), IMG("slow-morning")]), "Tasting night in three frames. Thank you for filling every seat.", "#tastingnight #recap"),
    (38, "09:00", "IMAGE", IMG("subscribe"), "Subscribers get next month's roast first. Join before Sunday.", "#coffeesubscription #firstaccess"),
]


def rows(start: date, prefix: str, limit_day: int | None = None) -> list[list[str]]:
    out = []
    for i, (off, at, fmt, files, caption, tags) in enumerate(PLAN, 1):
        if limit_day is None or off < limit_day:
            out.append([f"{prefix}-{i:02d}", fmt, files, caption, tags, (start + timedelta(days=off)).isoformat(), at, TZ, ""])
    return out


def to_csv(body: list[list[str]]) -> str:
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(HEADER)
    w.writerows(body)
    return buf.getvalue()


def _files(body: list[list[str]]) -> list[str]:
    return sorted({f for r in body for f in r[2].split("|")})


def _draft(c, csrf: str, cid: str, caption: str, fmt: str | None = None, assets: list[str] | None = None) -> dict:
    r = c.post(f"/api/clients/{cid}/drafts", headers=_h(csrf, True),
               json={"caption": caption, "format": fmt, "media": assets or []})
    r.raise_for_status()
    return r.json()


def _schedule(c, csrf: str, cid: str, conn: dict, draft: dict, minutes: int) -> str:
    due = (datetime.now(ZoneInfo(TZ)) + timedelta(minutes=minutes)).replace(second=0, microsecond=0)
    r = c.post(f"/api/clients/{cid}/drafts/{draft['id']}/schedule", headers=_h(csrf, True), json={
        "expected_version": draft["version"],
        "when": {"local_date": due.strftime("%Y-%m-%d"), "local_time": due.strftime("%H:%M"), "timezone": TZ},
        "destination": {"connection_id": conn["id"], "connection_generation": conn["generation"]}})
    if r.status_code != 200:
        raise SystemExit(f"schedule failed: {r.status_code} {r.json()['error']}")
    return due.isoformat()


def _open():
    c, csrf, me = _session()
    ids = {m["slug"]: m["client_id"] for m in me["memberships"]}
    return c, csrf, ids["acme-coffee-demo"], ids["birch-studio-demo"]


def seed() -> None:
    c, csrf, cid, birch = _open()
    conn = _connect(c, csrf, cid)
    print(f"connected: @{conn['username']} (simulated)")
    start = datetime.now(UTC).date() + timedelta(days=1)
    now = datetime.now(UTC)
    have = c.get(f"/api/clients/{cid}/schedule", params={
        "from": (now - timedelta(days=60)).isoformat(), "to": (now + timedelta(days=120)).isoformat(), "limit": 100}).json()
    if any((d["external_id"] or "").startswith("demo-") for d in have["items"]):
        print("the demo campaign is already there; nothing was changed")
        return
    body = rows(start, "demo-winter")
    assets: dict[str, str] = {}
    for f in _files(body):
        data, ctype = media(f)
        assets[f] = _upload(c, csrf, cid, data, ctype, "CAROUSEL", f)
        print(f"uploaded and verified {f}", flush=True)
    r = c.post(f"/api/clients/{cid}/imports/previews", headers=_h(csrf), json={
        "csv_text": to_csv(body), "file_name": "demo-winter-campaign.csv", "asset_ids": list(assets.values()), "disambiguation": {}})
    r.raise_for_status()
    p = r.json()
    if not p["can_commit"]:
        raise SystemExit([(x["row"], x["problems"]) for x in p["rows"] if x["problems"]])
    r = c.post(f"/api/clients/{cid}/imports/commits", headers=_h(csrf, True), json={
        "preview_id": p["id"], "content_hash": p["content_hash"],
        "destination": {k: p["destination"][k] for k in ("connection_id", "connection_generation")}})
    r.raise_for_status()
    print("import receipt:", r.json()["counts"])
    a = lambda n: assets[IMG(n)]  # noqa: E731
    for minutes, caption, fmt, ids in (
        (7, "Fresh out of the roaster this morning. Come smell the difference.\n\n#freshroast #coffee", "FEED_IMAGE", [a("single-origin")]),
        (9, "Good things come in small boxes.\n\n#coffeegifts #shoplocal", "FEED_IMAGE", [a("gift-box")]),
        (13, "How we brew it at the bar, step by step.\n\n#brewguide #pourover", "CAROUSEL", [a(f"brew-{i}") for i in (1, 2, 3)])):
        print("due for the simulator at", _schedule(c, csrf, cid, conn, _draft(c, csrf, cid, caption, fmt, ids), minutes))
    _draft(c, csrf, cid, "Spring menu teaser: guess the new syrup.\n\n#comingsoon", "FEED_IMAGE", [a("tasting")])
    _draft(c, csrf, cid, "Customer spotlight: ask Maya for a quote before we schedule this one.")
    _draft(c, csrf, birch, "Studio reel: three rebrands, one year. Waiting for the final cut.")
    print("drafts created for both clients")


def soon() -> None:
    c, csrf, cid, _ = _open()
    conn = _connect(c, csrf, cid)
    asset = _upload(c, csrf, cid, art("holiday-blend"), "image/jpeg", "FEED_IMAGE", IMG("holiday-blend"))
    d = _draft(c, csrf, cid, "The first tray of the afternoon just came out. See you at the bar.\n\n#freshroast #coffee", "FEED_IMAGE", [asset])
    print("due for the simulator at", _schedule(c, csrf, cid, conn, d, 7))


def pack() -> None:
    t = datetime.now(UTC).date().replace(day=1)
    for _ in range(2):                                   # the month after next: always free of seeded posts early on
        t = (t + timedelta(days=32)).replace(day=1)
    body = rows(t, f"demo-{t:%Y-%m}", 28)
    broken = [list(r) for r in body]
    broken[2][5] = f"{t:%Y-%m}-31" if t.month == 2 else "not-a-date"
    broken[4][2] = "demo-missing-file.mp4"
    out = {"campaign.csv": to_csv(body).encode(), "campaign-with-errors.csv": to_csv(broken).encode()}
    out |= {f: media(f)[0] for f in _files(body)}
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as tar:
        for name, data in out.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


if __name__ == "__main__":
    {"seed": seed, "soon": soon, "pack": pack}[sys.argv[1]]()
