"""Prompt 3 unit tests: profiles, sniffing, messages, redaction, and the R2 adapter against a stub
transport with a fake clock (no network; live R2 behaviour is NOT verified here)."""

from __future__ import annotations

import datetime as dt
from urllib.parse import parse_qs, urlsplit

import pytest
from botocore.stub import Stubber

from flipos_instagram import logredact
from flipos_instagram.media import clock, messages, probe, profiles
from flipos_instagram.media import storage as st
from flipos_instagram.media.profiles import AssetMeta, check_item, compose


# --- profiles (local demo limits; boundaries are inclusive) ---------------------------------------
def _img(w, h):
    return AssetMeta(kind="IMAGE", width=w, height=h)


def _vid(w, h, ms=5000, fps=30000, v="h264", a="aac"):
    return AssetMeta(kind="VIDEO", width=w, height=h, duration_ms=ms, frame_rate_milli=fps, video_codec=v,
                     audio_codec=a)


@pytest.mark.parametrize(("meta", "ok"), [
    (_img(320, 320), True), (_img(319, 319), False),            # min width
    (_img(1080, 1350), True), (_img(1080, 1351), False),        # 4:5 is the tallest allowed
    (_img(1910, 1000), True), (_img(1911, 1000), False),        # 1.91:1 is the widest allowed
])
def test_feed_image_boundaries(meta, ok):
    assert (check_item("FEED_IMAGE", meta) == []) is ok


@pytest.mark.parametrize(("meta", "code"), [
    (_vid(1080, 1920, ms=2999), "duration_too_short"), (_vid(1080, 1920, ms=90_001), "duration_too_long"),
    (_vid(1080, 1920, fps=22_000), "frame_rate_out_of_range"), (_vid(1080, 1920, v="vp9"), "video_codec_unsupported"),
    (_vid(1920, 1080), "aspect_ratio_too_wide"), (_img(1080, 1920), "kind_not_allowed"),
])
def test_reel_rejections_name_the_rule(meta, code):
    codes = [i.code for i in check_item("REEL", meta)]
    assert code in codes, codes
    assert all(i.suggestion for i in check_item("REEL", meta))


def test_reel_boundaries_accept():
    assert check_item("REEL", _vid(1080, 1920, ms=3000)) == []
    assert check_item("REEL", _vid(1080, 1920, ms=90_000, a=None)) == []


def test_composition_states_and_limits():
    assert compose(None, []).state == "none"
    assert compose(None, [_img(1080, 1080)]).state == "invalid"
    assert compose("CAROUSEL", [_img(1080, 1080)]).state == "incomplete"
    assert compose("CAROUSEL", [_img(1080, 1080)] * 10).state == "complete"
    eleven = compose("CAROUSEL", [_img(1080, 1080)] * 11)
    assert eleven.state == "invalid" and eleven.issues[0].code == "too_many_items"
    mixed = compose("CAROUSEL", [_img(1080, 1080), _vid(1080, 1080), _img(100, 100)])
    assert mixed.state == "invalid" and [i.item for i in mixed.issues] == [3]  # the exact position
    caps = profiles.capabilities()
    assert caps["formats"]["FEED_IMAGE"]["image"]["min_width_px"] == 320
    assert caps["source"].startswith("local demo limits")


def test_sniff_uses_bytes_not_names():
    assert probe.sniff(b"\xff\xd8\xff\xe0rest") == "image/jpeg"
    assert probe.sniff(b"\x89PNG\r\n\x1a\nrest") == "image/png"
    assert probe.sniff(b"\x00\x00\x00\x18ftypisom") == "video/mp4"
    assert probe.sniff(b"\x00\x00\x00\x14ftypqt  ") == "video/quicktime"
    assert probe.sniff(b"\x00\x00\x00\x18ftypheic") == "image/heif"
    assert probe.sniff(b"<html><body>") is None


def test_png_named_as_jpeg_message_explains_the_conversion():
    msg, remedy = messages.rejection("type_mismatch", declared="image/jpeg", actual="image/png")
    assert "PNG" in msg and ".png" in remedy and "converted to JPEG" in remedy
    for code in ("empty_file", "image_corrupt", "video_corrupt", "dimensions_too_large", "unknown_code_x"):
        m, r = messages.rejection(code)
        assert m and r


def test_probe_resource_limit_is_not_bad_media():
    assert probe.hit_resource_limit(probe.ProcResult(-9, b"", b"", False))
    assert probe.hit_resource_limit(probe.ProcResult(1, b"", b"x: Cannot allocate memory\n", False))
    assert not probe.hit_resource_limit(probe.ProcResult(1, b"", b"partial file\n", False))


def test_redaction_covers_media_capabilities_and_presigned_urls():
    line = ('PUT /api/media/uploads/u1/content?exp=1767225600&sig=AbC_123 HTTP/1.1 200 '
            'https://acct.r2.cloudflarestorage.com/b/k?X-Amz-Algorithm=AWS4-HMAC-SHA256'
            '&X-Amz-Credential=AKIDSYNTH%2F20260101%2Fauto%2Fs3%2Faws4_request&X-Amz-Signature=deadbeef')
    out = logredact.redact(line)
    for secret in ("AbC_123", "AKIDSYNTH", "deadbeef"):
        assert secret not in out
    assert "/api/media/uploads/u1/content" in out and "sig=[redacted]" in out


# --- R2 adapter: stub transport + fake clock -----------------------------------------------------
FIXED = dt.datetime(2026, 1, 2, 3, 4, 5, tzinfo=dt.UTC)


@pytest.fixture
def r2(monkeypatch):
    import botocore.auth

    monkeypatch.setattr(botocore.auth, "get_current_datetime", lambda *a, **k: FIXED.replace(tzinfo=None))
    monkeypatch.setattr(clock, "now", lambda: FIXED)
    return st.R2Storage(account_id="acct0synthetic", access_key_id="AKIDSYNTHETIC",
                        secret_access_key="synthetic-secret-never-in-url", bucket="flipos-test")


def test_r2_presigned_put_is_narrow_and_time_limited(r2):
    exp = FIXED + dt.timedelta(minutes=15)
    key = "staging/00000000-0000-0000-0000-0000000000c1/00000000-0000-0000-0000-0000000000a1"
    p = r2.presign_put(upload_id="u", key=key, content_type="image/jpeg", content_length=1234, expires_at=exp)
    u = urlsplit(p.url)
    q = parse_qs(u.query)
    assert u.scheme == "https" and u.hostname == "acct0synthetic.r2.cloudflarestorage.com"
    assert u.path == f"/flipos-test/{key}"
    assert q["X-Amz-Expires"] == ["900"] and q["X-Amz-Date"] == ["20260102T030405Z"]
    signed = q["X-Amz-SignedHeaders"][0].split(";")
    assert {"host", "content-type", "content-length"} <= set(signed)  # type and exact size are bound
    assert "synthetic-secret-never-in-url" not in p.url
    assert p.headers == {"Content-Type": "image/jpeg"} and p.max_bytes == 1234
    again = r2.presign_put(upload_id="u", key=key, content_type="image/jpeg", content_length=1234, expires_at=exp)
    assert again.url == p.url  # deterministic under the fake clock
    other = r2.presign_put(upload_id="u", key=key, content_type="image/png", content_length=1234, expires_at=exp)
    assert parse_qs(urlsplit(other.url).query)["X-Amz-Signature"] != q["X-Amz-Signature"]  # type is bound


def test_r2_presign_refuses_unsafe_keys(r2):
    with pytest.raises(ValueError):
        r2.presign_put(upload_id="u", key="../etc/passwd", content_type="image/jpeg", content_length=1,
                       expires_at=FIXED + dt.timedelta(minutes=1))


def test_r2_copy_is_bounded_and_errors_do_not_leak(r2):
    src = "staging/00000000-0000-0000-0000-0000000000c1/00000000-0000-0000-0000-0000000000a1"
    dst = "snapshots/00000000-0000-0000-0000-0000000000c1/00000000-0000-0000-0000-0000000000a1/" + "a" * 32
    with Stubber(r2.client) as stub:
        stub.add_response("head_object", {"ContentLength": 100}, {"Bucket": "flipos-test", "Key": src})
        stub.add_response("copy_object", {}, {"Bucket": "flipos-test", "Key": dst,
                                              "CopySource": {"Bucket": "flipos-test", "Key": src}})
        stub.add_response("head_object", {"ContentLength": 100}, {"Bucket": "flipos-test", "Key": dst})
        assert r2.copy_bounded(src, dst, 100) == 100
        stub.assert_no_pending_responses()
    with Stubber(r2.client) as stub:
        stub.add_response("head_object", {"ContentLength": 101}, {"Bucket": "flipos-test", "Key": src})
        with pytest.raises(st.ObjectTooLarge):
            r2.copy_bounded(src, dst, 100)
    with Stubber(r2.client) as stub:
        stub.add_client_error("head_object", "404", "Not Found", 404)
        assert r2.stat(src) is None
    with Stubber(r2.client) as stub:
        stub.add_client_error("head_object", "AccessDenied", "secret detail AKIDSYNTHETIC", 403)
        with pytest.raises(st.StorageUnavailable) as e:
            r2.stat(src)
        assert "AKIDSYNTHETIC" not in str(e.value) and e.value.__cause__ is None


def test_r2_misconfiguration_fails_closed_without_local_fallback(monkeypatch):
    from flipos_instagram.settings import get_settings

    s = get_settings()
    monkeypatch.setattr(s, "storage_backend", "r2")
    monkeypatch.setattr(s, "r2_bucket", None)
    with pytest.raises(st.StorageMisconfigured):
        st.get_storage()
    assert st.storage_status() == ("r2", "misconfigured")


def test_web_capabilities_fixture_matches_the_server():
    # The web pre-check is tested against apps/web/lib/fixtures/media-capabilities.json, a byte-identical
    # copy of this file (scripts/e2e-media.sh compares them). Regenerate both if the profile changes.
    import json
    from pathlib import Path

    fixture = json.loads((Path(__file__).parents[1] / "fixtures" / "media-capabilities.json").read_text())
    assert fixture == json.loads(json.dumps(profiles.capabilities()))
