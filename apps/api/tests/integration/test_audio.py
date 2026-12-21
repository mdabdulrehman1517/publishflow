"""Uploaded music and embedded audio with the REAL ffmpeg: upload checks, library, mixing, trims, volumes, fades,
image Reels, failures and tenancy. Sound is measured in the finished files, not assumed from the arguments."""

from __future__ import annotations

import functools
import re
import subprocess
import tempfile
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select, update

from flipos_instagram.media import render
from flipos_instagram.media import storage as st
from flipos_instagram.models import MediaRender, UploadAsset
from flipos_instagram.settings import get_settings
from tests.support import media_fixtures as fx
from tests.support import mediaflow as mf
from tests.support import schedflow as sf

ENC = {"audio/mpeg": ("mp3", ["-c:a", "libmp3lame", "-b:a", "128k"]), "audio/wav": ("wav", ["-c:a", "pcm_s16le"]),
       "audio/mp4": ("m4a", ["-c:a", "aac", "-f", "ipod"])}


@functools.cache
def tone(ctype: str = "audio/mpeg", hz: int = 1000, seconds: float = 8, hz2: int | None = None) -> bytes:
    """``hz`` for the first half and ``hz2`` for the second (default: the same)."""
    ext, enc = ENC[ctype]
    half = seconds / 2
    with tempfile.TemporaryDirectory() as t:
        out = Path(t) / f"x.{ext}"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                        f"sine=frequency={hz}:duration={half}", "-f", "lavfi", "-i",
                        f"sine=frequency={hz2 or hz}:duration={half}", "-filter_complex", "[0][1]concat=n=2:v=0:a=1",
                        *enc, str(out)], check=True, timeout=60)
        return out.read_bytes()


def level(data: bytes, hz: int, start: float = 0.5, dur: float = 1.0) -> float:
    """Mean level in dB of a narrow band around ``hz`` in a part of a file's sound."""
    with tempfile.NamedTemporaryFile(suffix=".bin") as f:
        f.write(data)
        f.flush()
        r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-ss", str(start), "-t", str(dur), "-i", f.name, "-vn",
                            "-af", f"bandpass=f={hz}:width_type=h:w=60,bandpass=f={hz}:width_type=h:w=60,volumedetect",
                            "-f", "null", "-"], capture_output=True, text=True, timeout=60, check=True)
    return float(re.search(r"mean_volume: (-?[\d.]+|-inf) dB", r.stderr).group(1))


def streams(data: bytes) -> str:
    with tempfile.NamedTemporaryFile(suffix=".mp4") as f:
        f.write(data)
        f.flush()
        return subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                               "stream=codec_name,width,height,r_frame_rate:format=duration", "-of", "compact", f.name],
                              capture_output=True, text=True, check=True).stdout


def drain() -> list[str]:
    out = []
    while (r := render.process_one("test-render")) is not None:
        out.append(r)
    return out


class Kit:
    def __init__(self, s, cid):
        self.s, self.cid, self.base = s, cid, f"/api/clients/{cid}"

    def post(self, path, body):
        return self.s.client.post(self.base + path, headers=self.s.h(), json=body)

    def track(self, data=None, ctype="audio/mpeg", title="Synthetic tone") -> dict:
        up = mf.upload(self.s, self.cid, data or tone(ctype), ctype, "AUDIO", filename="tone.mp3")
        assert up["status"] == "READY", up
        r = self.post("/audio/tracks", {"asset_id": up["asset"]["id"], "title": title, "rights_basis": "owned",
                                        "rights_confirmed": True})
        assert r.status_code == 201, r.text
        return r.json()

    def video_draft(self, *, audio=True, fmt="REEL") -> tuple[dict, str]:
        vid = mf.asset_id(self.s, self.cid, fx.video(540, 960, 6, audio=audio), "video/mp4", "REEL")
        r = mf.create_draft(self.s, self.cid, caption="c", fmt=fmt, media=[vid])
        assert r.status_code == 201, r.text
        return r.json(), vid

    def render(self, draft, source, **kw):
        return self.post(f"/drafts/{draft['id']}/audio-renders", {"source_asset_id": source, **kw})

    def done(self, draft, source, **kw) -> dict:
        r = self.render(draft, source, **kw)
        assert r.status_code == 202, r.text
        assert drain() == ["ready"]
        return next(x for x in self.renders(draft) if x["id"] == r.json()["id"])

    def renders(self, draft) -> list[dict]:
        return self.s.client.get(f"{self.base}/drafts/{draft['id']}/audio-renders").json()["items"]

    def bytes_of(self, asset) -> bytes:
        r = self.s.client.get(f"{self.base}/assets/{asset}/preview")
        assert r.status_code == 200, r.text
        return r.content

    def save(self, draft, media, audio, fmt="REEL"):
        cur = self.s.client.get(f"{self.base}/drafts/{draft['id']}").json()
        return self.s.client.patch(f"{self.base}/drafts/{draft['id']}", headers=self.s.h(), json={
            "caption": cur["caption"], "expected_revision": cur["revision"], "format": fmt, "media": media, "audio": audio})


@pytest.fixture
def kit(world, session_for):
    return Kit(session_for(world.email("alice"), world.password), str(world.clients["a"].id))


# ============================================================================================ uploads
@pytest.mark.parametrize("ctype", list(ENC))
def test_mp3_wav_and_m4a_are_verified_and_measured(kit, ctype):
    up = mf.upload(kit.s, kit.cid, tone(ctype), ctype, "AUDIO", filename="song")
    assert up["status"] == "READY", up
    a = up["asset"]
    assert a["kind"] == "AUDIO" and abs(a["duration_ms"] - 8000) < 150 and a["width"] is None
    assert kit.s.client.get(f"{kit.base}/assets/{a['id']}/preview").headers["content-type"].startswith("audio/")


def test_corrupt_disguised_long_and_oversized_audio_is_refused(kit, monkeypatch):
    good = tone("audio/mp4")

    def code(data, ctype="audio/mpeg"):
        up = mf.upload(kit.s, kit.cid, data, ctype, "AUDIO")
        assert up["status"] == "REJECTED", up
        return up["error"]["code"]
    code(fx.jpeg(1080, 1080))                                    # an image called mp3
    code(b"ID3" + b"\x00" * 5000)                                 # only a header
    code(fx.video(), "audio/mp4")                                 # a video called m4a
    code(fx.truncated(good, 0.6), "audio/mp4")
    wav = bytearray(tone("audio/wav"))
    code(bytes(wav[: len(wav) // 2]), "audio/wav")                # shorter than its header says
    monkeypatch.setattr(get_settings(), "audio_max_duration_seconds", 5)
    assert code(tone()) == "audio_too_long"
    monkeypatch.setattr(get_settings(), "audio_max_bytes", 2000)
    assert mf.start(kit.s, kit.cid, size=5000, content_type="audio/mpeg", purpose="AUDIO").status_code == 422
    assert mf.start(kit.s, kit.cid, size=900, content_type="audio/mpeg", purpose="REEL").status_code == 422
    assert mf.start(kit.s, kit.cid, size=900, content_type="image/jpeg", purpose="AUDIO").status_code == 422


def test_library_needs_the_rights_confirmation_and_audio_is_never_post_media(kit):
    up = mf.upload(kit.s, kit.cid, tone(), "audio/mpeg", "AUDIO")
    body = {"asset_id": up["asset"]["id"], "title": "T", "rights_basis": "licensed"}
    assert kit.post("/audio/tracks", body).status_code == 422
    assert kit.post("/audio/tracks", {**body, "rights_confirmed": False}).status_code == 422
    r = kit.post("/audio/tracks", {**body, "rights_confirmed": True, "rights_note": "INV-1"})
    assert r.status_code == 201 and r.json()["rights_confirmed_at"] and r.json()["duration_ms"] > 7800
    assert mf.create_draft(kit.s, kit.cid, fmt="REEL", media=[up["asset"]["id"]]).status_code == 422
    tid = r.json()["id"]
    assert [t["id"] for t in kit.s.client.get(f"{kit.base}/audio/tracks").json()["items"]] == [tid]
    assert kit.s.client.post(f"{kit.base}/audio/tracks/{tid}/archive", headers=kit.s.h()).status_code == 204
    assert kit.s.client.get(f"{kit.base}/audio/tracks").json()["items"] == []


# ============================================================================================ the finished sound
def test_mix_contains_both_sounds_and_the_original_is_untouched(kit, db):
    t = kit.track()                                               # 1000 Hz; the video itself carries 440 Hz
    draft, vid = kit.video_draft()
    before = kit.bytes_of(vid)
    out = kit.bytes_of(kit.done(draft, vid, track_id=t["id"])["output_asset_id"])
    assert level(before, 1000) < -45 and level(before, 440) > -35
    assert level(out, 1000) > -35 and level(out, 440) > -35
    assert "codec_name=h264" in streams(out) and "codec_name=aac" in streams(out)
    assert "width=540|height=960" in streams(out) and abs(float(re.search(r"duration=([\d.]+)", streams(out))[1]) - 6) < 0.3
    assert kit.bytes_of(vid) == before
    assert kit.s.client.get(f"{kit.base}/drafts/{draft['id']}").json()["media"][0]["asset_id"] == vid


def test_volumes_and_mute_are_measurable(kit):
    t = kit.track()
    draft, vid = kit.video_draft()
    full = kit.bytes_of(kit.done(draft, vid, track_id=t["id"], mute_original=True)["output_asset_id"])
    half = kit.bytes_of(kit.done(draft, vid, track_id=t["id"], mute_original=True, music_volume=50)["output_asset_id"])
    quiet = kit.bytes_of(kit.done(draft, vid, track_id=t["id"], original_volume=25)["output_asset_id"])
    assert level(full, 440) < -45                                                       # the original is gone
    assert level(full, 1000) - level(half, 1000) == pytest.approx(6, abs=0.7)            # half amplitude = -6 dB
    assert level(kit.bytes_of(vid), 440) - level(quiet, 440) == pytest.approx(12, abs=1)  # a quarter = -12 dB


def test_trim_start_end_and_fades(kit):
    t = kit.track(tone(hz=1000, hz2=2000))                        # 0-4 s: 1000 Hz, 4-8 s: 2000 Hz
    draft, vid = kit.video_draft(audio=False)
    second = kit.bytes_of(kit.done(draft, vid, track_id=t["id"], start_ms=4500, end_ms=7000)["output_asset_id"])
    assert level(second, 2000) > -35 and level(second, 1000) < -45
    assert level(second, 2000, start=3.5) < -60                                         # silence after the selected end
    fade = kit.bytes_of(kit.done(draft, vid, track_id=t["id"], start_ms=0, end_ms=4000, fade_in_ms=2000,
                                 fade_out_ms=2000)["output_asset_id"])
    middle = level(fade, 1000, 1.9, 0.2)
    assert level(fade, 1000, 0, 0.3) < middle - 10 and level(fade, 1000, 3.7, 0.25) < middle - 10


def test_image_becomes_a_reel_only_when_confirmed(kit):
    t = kit.track()
    img = mf.asset_id(kit.s, kit.cid, fx.jpeg(1080, 1080), "image/jpeg", "FEED_IMAGE")
    draft = mf.create_draft(kit.s, kit.cid, caption="c", fmt="FEED_IMAGE", media=[img]).json()
    r = kit.render(draft, img, track_id=t["id"])
    assert r.status_code == 422 and r.json()["error"]["fields"][0]["code"] == "confirmation_required"
    done = kit.done(draft, img, track_id=t["id"], image_to_reel=True, duration_ms=4000)
    data = kit.bytes_of(done["output_asset_id"])
    assert done["kind"] == "IMAGE_REEL" and "width=1080|height=1920|r_frame_rate=30/1" in streams(data)
    assert level(data, 1000) > -35
    audio = {"mode": "mixed", "render_id": done["id"]}
    assert kit.save(draft, [done["output_asset_id"]], audio, fmt="FEED_IMAGE").status_code == 422
    r = kit.save(draft, [done["output_asset_id"]], audio)
    assert r.status_code == 200 and r.json()["format"] == "REEL" and r.json()["audio"]["mode"] == "mixed"


# ============================================================================================ gates
def test_scheduling_waits_for_the_render_and_a_failed_one_changes_nothing(world, session_for, sim, monkeypatch, db):
    sf.freeze(monkeypatch)
    s, cid, dest = sf.connect(world, session_for, sim)
    kit = Kit(s, cid)
    t = kit.track()
    draft, vid = kit.video_draft()
    when = sf.when("2026-12-21", "09:00", "UTC")
    r = kit.render(draft, vid, track_id=t["id"])
    assert r.status_code == 202 and r.json()["status"] == "QUEUED"
    rid = r.json()["id"]
    assert kit.render(draft, vid, track_id=t["id"]).json()["id"] == rid                  # the same request is one job
    assert kit.save(draft, [vid], {"mode": "mixed", "render_id": rid}).status_code == 422  # not finished
    r = sf.schedule(s, cid, draft, dest, when)
    assert r.status_code >= 400 and "audio_processing" in r.text
    db.execute(update(UploadAsset).where(UploadAsset.id == uuid.UUID(t["asset_id"])).values(sha256="0" * 64))
    db.commit()                                                                         # stored bytes no longer match
    assert drain() == ["failed"]
    (failed,) = kit.renders(draft)
    assert failed["status"] == "FAILED" and failed["error_code"] == "source_changed" and failed["output_asset_id"] is None
    assert kit.save(draft, [vid], {"mode": "mixed", "render_id": rid}).status_code == 422
    cur = s.client.get(f"{kit.base}/drafts/{draft['id']}").json()
    assert cur["revision"] == draft["revision"] and cur["media"][0]["asset_id"] == vid
    assert sf.schedule(s, cid, cur, dest, when).status_code == 200                       # the original can still go out


def test_saved_audio_is_bound_to_its_video_and_revision(world, session_for, sim, monkeypatch):
    sf.freeze(monkeypatch)
    s, cid, dest = sf.connect(world, session_for, sim)
    kit = Kit(s, cid)
    t = kit.track()
    draft, vid = kit.video_draft()
    done = kit.done(draft, vid, track_id=t["id"])
    audio = {"mode": "mixed", "render_id": done["id"]}
    assert kit.save(draft, [vid], audio).status_code == 422                              # audio of another file
    r = kit.save(draft, [done["output_asset_id"]], audio)
    assert r.status_code == 200, r.text
    r = sf.schedule(s, cid, r.json(), dest, sf.when("2026-12-21", "09:00", "UTC"))
    assert r.status_code == 200 and r.json()["audio"]["mode"] == "mixed", r.text
    other, _ = kit.video_draft()
    assert kit.save(other, [done["output_asset_id"]], audio).status_code == 422          # a render of another post


def test_other_clients_and_viewers_get_nothing(kit, world, session_for):
    t = kit.track()
    draft, vid = kit.video_draft()
    carol = Kit(session_for(world.email("carol"), world.password), str(world.clients["b"].id))
    assert carol.s.client.get(f"{kit.base}/audio/tracks").status_code == 404
    assert carol.s.client.get(f"{carol.base}/audio/tracks").json()["items"] == []
    d2, v2 = carol.video_draft()
    assert carol.render(d2, v2, track_id=t["id"]).status_code == 422
    assert carol.render(d2, vid, mute_original=True).status_code == 422
    assert carol.render(draft, v2, mute_original=True).status_code == 404
    assert carol.post("/audio/tracks", {"asset_id": t["asset_id"], "title": "x", "rights_basis": "owned",
                                        "rights_confirmed": True}).status_code == 422
    dave = Kit(session_for(world.email("dave"), world.password), kit.cid)
    assert dave.render(draft, vid, mute_original=True).status_code == 403
    r = kit.s.client.post(f"{kit.base}/drafts/{draft['id']}/audio-renders", json={"source_asset_id": vid})
    assert r.status_code == 403                                                          # no CSRF token


def test_time_limit_and_lost_lease_leave_no_output(kit, db, monkeypatch):
    t = kit.track()
    draft, vid = kit.video_draft()
    monkeypatch.setattr(get_settings(), "audio_render_timeout_seconds", 0.01)
    kit.render(draft, vid, track_id=t["id"])
    assert drain() == ["failed"] and kit.renders(draft)[0]["error_code"] == "render_timeout"
    monkeypatch.setattr(get_settings(), "audio_render_timeout_seconds", 60.0)
    assert kit.render(draft, vid, track_id=t["id"]).json()["status"] == "QUEUED"          # asking again makes a new one
    real = render.render

    def slow(job, storage, work):
        out = real(job, storage, work)
        db.execute(update(MediaRender).where(MediaRender.id == job.id).values(lease_token=uuid.uuid4()))
        db.commit()                                                                      # another worker took it over
        return out
    monkeypatch.setattr(render, "render", slow)
    assert render.process_one("w1") == "stale"
    root = Path(get_settings().media_root) / "assets"
    stored = {str(p.relative_to(root.parent)) for p in root.rglob("*") if p.is_file()}
    assert stored == set(db.execute(select(UploadAsset.storage_key)
                                    .where(UploadAsset.storage_key.like("assets/%"))).scalars())   # no orphan file


def test_ffmpeg_arguments_carry_no_user_text(kit, monkeypatch):
    evil = "$(touch x); -i http://evil/ 'x"
    t = kit.track(title=evil)
    draft, vid = kit.video_draft()
    seen = []
    real = render.probe.run
    monkeypatch.setattr(render.probe, "run", lambda argv, **kw: seen.append(argv) or real(argv, **kw))
    kit.done(draft, vid, track_id=t["id"])
    argv = seen[0]
    assert isinstance(argv, list) and "evil" not in " ".join(argv) and argv.count("-protocol_whitelist") == 2
    assert isinstance(st.get_storage(), st.LocalStorage)
