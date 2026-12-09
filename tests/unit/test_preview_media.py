"""Console-local preview face: pure helpers + wire contract.

Complements ``test_console_contract.test_preview_lists_real_clips...`` with
unit-level coverage of Range parsing, media resolution (traversal defence),
list-suffix aliasing, probe() facts and the 405 method guard.  Every check is
offline; real mp4 bytes come from the session ``ab_env`` fixture.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from console import preview
from tests import ab_support as S


# --------------------------------------------------------------------------
# 1) _parse_range pure function
# --------------------------------------------------------------------------
def test_parse_range_cases() -> None:
    assert preview._parse_range(None, 1000) is None
    assert preview._parse_range("bytes=0-99", 1000) == (0, 99)
    assert preview._parse_range("bytes=100-", 1000) == (100, 999)
    assert preview._parse_range("bytes=-50", 1000) == (950, 999)
    # clamp end beyond EOF
    assert preview._parse_range("bytes=10-99999", 1000) == (10, 999)
    assert preview._parse_range("", 1000) is None  # empty header == no Range
    for bad in ("bytes=", "bytes=-", "bytes=5-3", "bytes=1000-",
                "bytes=0-1,2-3", "items=0-1", "bytes=abc-def"):
        with pytest.raises(preview.RangeError):
            preview._parse_range(bad, 1000)
    with pytest.raises(preview.RangeError):
        preview._parse_range("bytes=0-1", 0)  # empty file


# --------------------------------------------------------------------------
# 2) _resolve_media traversal / shape defence
# --------------------------------------------------------------------------
def test_resolve_media_rejects_unsafe_refs(tmp_path) -> None:
    media = tmp_path / "clips"
    media.mkdir()
    good = media / "ok.mp4"
    good.write_bytes(b"\x00\x01\x02")
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"x")

    cases = [
        {"media": "clips/ok.mp4"},                 # v2 string ref
        {"path": {"file": "clips/ok.mp4"}},        # legacy dict ref
        {"media": {"media_path": "clips/ok.mp4"}},
    ]
    for clip in cases:
        assert preview._resolve_media(tmp_path, clip) == good.resolve()

    unsafe = [
        {"media": "/etc/passwd"},
        {"media": "https://evil/x.mp4"},
        {"media": "clips/../outside.mp4"},
        {"media": "..%2foutside.mp4"},
        {"media": "clips/ok.txt"},                  # wrong suffix
        {"media": ""},
        {},
        {"media": {"url": "../outside.mp4"}},
    ]
    for clip in unsafe:
        assert preview._resolve_media(tmp_path, clip) is None, clip

    # A file existing but outside the bundle dir is still rejected.
    assert preview._resolve_media(media, {"media": "../outside.mp4"}) is None
    assert outside.read_bytes() == b"x"


# --------------------------------------------------------------------------
# 3) Wire contract with the real ACTIVE bundle fixture
# --------------------------------------------------------------------------
def _env_client(ab_env: S.AbEnv) -> tuple[TestClient, S.AbEnv]:
    return TestClient(S.make_console_app(ab_env)), ab_env  # preview is shell-local; no upstream


def test_preview_list_suffix_aliases(ab_env: S.AbEnv) -> None:
    client, _ = _env_client(ab_env)
    bodies = []
    for path in ("/api/preview", "/api/preview/", "/api/preview/clips",
                 "/api/preview/index"):
        body = S.assert_ok(client.get(path))["data"]
        assert body["carrier"] == "local_mp4"
        assert body["live_stream"] is False
        bodies.append(body)
    assert all(b == bodies[0] for b in bodies), "all list aliases must agree"


def test_preview_clip_entries_have_safe_fields(ab_env: S.AbEnv) -> None:
    client, _ = _env_client(ab_env)
    clips = S.assert_ok(client.get("/api/preview/clips"))["data"]["clips"]
    assert clips
    for c in clips:
        assert set(c) >= {"clip_id", "url", "media", "bytes", "available"}
        assert "://" not in (c["media"] or "")
        assert not (c["media"] or "").startswith("/")
        assert c["url"] is None or c["url"].startswith("/api/preview/")


def test_preview_method_guard_and_traversal(ab_env: S.AbEnv) -> None:
    client, _ = _env_client(ab_env)
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        err = S.assert_err(client.request(method, "/api/preview/clips"), 405, 405)
        assert "read-only" in err["message"]
    for path in ("/api/preview/a/b", "/api/preview/%2e%2e%2fsecret",
                 "/api/preview/no-such-clip"):
        S.assert_err(client.get(path), 404, 404)


def test_preview_probe_reflects_real_media(ab_env: S.AbEnv) -> None:
    facts = preview.probe(ab_env.policy)
    assert facts["preview_media"] is True
    assert facts["preview_range"] is True
    assert facts["preview_bundle"] == S.active_payload(ab_env)["bundle_version"]
    assert facts["preview_available_clips"] >= 1


def test_preview_ready_includes_media_facts(ab_env: S.AbEnv) -> None:
    client, _ = _env_client(ab_env)
    body = S.assert_ok(client.get("/ready"))["data"]
    assert body["preview_media"] is True
    assert body["preview_range"] is True
    assert body["preview_available_clips"] >= 1


def test_preview_suffix_range(ab_env: S.AbEnv) -> None:
    client, _ = _env_client(ab_env)
    cid = next(c["clip_id"] for c in
               S.assert_ok(client.get("/api/preview/clips"))["data"]["clips"]
               if c["available"])
    full = client.get(f"/api/preview/{cid}").content
    size = len(full)
    tail = client.get(f"/api/preview/{cid}", headers={"Range": "bytes=-10"})
    assert tail.status_code == 206
    assert tail.headers["content-range"] == f"bytes {size - 10}-{size - 1}/{size}"
    assert tail.content == full[-10:]


# --------------------------------------------------------------------------
# 4) Offline audio, multi-version, Chinese clip_id & general audio tests
# --------------------------------------------------------------------------
def _write_manifest(bundle_dir, bundle_version: str, clips: list[dict]) -> None:
    import json

    bundle_dir.mkdir(parents=True, exist_ok=True)
    (bundle_dir / "manifest.json").write_text(
        json.dumps({"bundle_version": bundle_version, "clips": clips}, ensure_ascii=False),
        encoding="utf-8",
    )


def _offline_client(bundles_dir, *, general_audio_dir=None) -> TestClient:
    from console.shell import create_app

    policy: dict[str, object] = {"bundles_dir": str(bundles_dir)}
    if general_audio_dir is not None:
        policy["general_audio_dir"] = str(general_audio_dir)
    return TestClient(create_app(policy=policy))


@pytest.mark.parametrize(
    ("ext", "expected_mime"),
    [
        (".mp3", "audio/mpeg"),
        (".wav", "audio/wav"),
        (".aac", "audio/aac"),
        (".m4a", "audio/mp4"),
        (".ogg", "audio/ogg"),
    ],
)
def test_audio_content_type_and_range(tmp_path, ext: str, expected_mime: str) -> None:
    bundles = tmp_path / "bundles"
    bdir = bundles / "v-audio-1"
    (bdir / "clips").mkdir(parents=True)
    payload = b"0123456789ABCDEF" * 4
    (bdir / "clips" / f"bgm{ext}").write_bytes(payload)
    _write_manifest(
        bdir,
        "v-audio-1",
        [
            {
                "clip_id": "bgm-1",
                "media": f"clips/bgm{ext}",
                "clip_type": "music",
                "clip_phase": "bgm",
                "duration_ms": 12345,
            }
        ],
    )
    client = _offline_client(bundles)

    full = client.get("/api/preview/v-audio-1/bgm-1")
    assert full.status_code == 200
    assert full.headers["content-type"].startswith(expected_mime)
    assert full.content == payload

    part = client.get("/api/preview/v-audio-1/bgm-1", headers={"Range": "bytes=4-15"})
    assert part.status_code == 206
    assert part.headers["content-type"].startswith(expected_mime)
    assert part.headers["content-range"] == f"bytes 4-15/{len(payload)}"
    assert part.content == payload[4:16]

    bad = client.get("/api/preview/v-audio-1/bgm-1", headers={"Range": "bytes=9999-"})
    assert bad.status_code == 416

    head = client.head("/api/preview/v-audio-1/bgm-1")
    assert head.status_code == 200
    assert head.headers["content-type"].startswith(expected_mime)
    assert int(head.headers["content-length"]) == len(payload)


def test_two_segment_chinese_clip_id_without_active_bundle(tmp_path) -> None:
    bundles = tmp_path / "bundles"
    bdir = bundles / "v-talent-1"
    (bdir / "clips").mkdir(parents=True)
    video_bytes = b"FAKE_MP4_DATA_ZH"
    (bdir / "clips" / "opening.mp4").write_bytes(video_bytes)
    _write_manifest(
        bdir,
        "v-talent-1",
        [
            {
                "clip_id": "开场白_01",
                "media": "clips/opening.mp4",
                "clip_type": "opening",
                "clip_phase": "opening",
                "duration_ms": 5000,
            }
        ],
    )
    # Intentionally do NOT create active_bundle.json
    assert not (bundles / "active_bundle.json").exists()
    client = _offline_client(bundles)

    resp = client.get("/api/preview/v-talent-1/%E5%BC%80%E5%9C%BA%E7%99%BD_01")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("video/mp4")
    assert resp.content == video_bytes


def test_two_segment_traversal_and_encoded_slash_blocked(tmp_path) -> None:
    bundles = tmp_path / "bundles"
    bdir = bundles / "v-safe"
    (bdir / "clips").mkdir(parents=True)
    (bdir / "clips" / "ok.mp4").write_bytes(b"OK")
    (bundles / "secret.mp4").write_bytes(b"SECRET")
    _write_manifest(
        bdir,
        "v-safe",
        [{"clip_id": "ok-1", "media": "clips/ok.mp4"}],
    )
    client = _offline_client(bundles)

    for path in (
        "/api/preview/v-safe/ok-1/extra",
        "/api/preview/../ok-1",
        "/api/preview/v-safe/%2e%2e/ok-1",
        "/api/preview/v-safe/a%2Fb",
        "/api/preview/v-safe%2Fok-1",
    ):
        resp = client.get(path)
        assert resp.status_code == 404, path

    # Direct handle() call with literal %2F must also be rejected
    res = preview.handle("/api/preview/v-safe/ok%2F1", "GET", {}, {"bundles_dir": str(bundles)}, "tid")
    assert res.status_code == 404


def test_general_audio_routing_and_empty_guard(tmp_path) -> None:
    bundles = tmp_path / "bundles"
    gen_dir = tmp_path / "general_audio"
    gen_dir.mkdir(parents=True)
    (gen_dir / "user_enter.mp3").write_bytes(b"ENTER_MP3")

    vgen = bundles / "v-general-001"
    (vgen / "clips").mkdir(parents=True)
    (vgen / "clips" / "gift.wav").write_bytes(b"GIFT_WAV")
    (vgen / "clips" / "like.ogg").write_bytes(b"LIKE_OGG")
    _write_manifest(
        vgen,
        "v-general-001",
        [
            {"clip_id": "g-gift", "trigger_type": "user_gift", "media": "clips/gift.wav"},
            {"clip_id": "general-user_like", "media": "clips/like.ogg"},
        ],
    )
    client = _offline_client(bundles, general_audio_dir=gen_dir)

    assert client.get("/api/preview/general").status_code == 404
    assert client.get("/api/preview/general/").status_code == 404
    assert client.get("/api/preview/general/a/b").status_code == 404
    assert preview.handle(
        "/api/preview/general/a%2Fb", "GET", {}, {"bundles_dir": str(bundles)}, "tid"
    ).status_code == 404

    r_enter = client.get("/api/preview/general/user_enter")
    assert r_enter.status_code == 200
    assert r_enter.headers["content-type"].startswith("audio/mpeg")
    assert r_enter.content == b"ENTER_MP3"

    r_gift = client.get("/api/preview/general/user_gift")
    assert r_gift.status_code == 200
    assert r_gift.headers["content-type"].startswith("audio/wav")
    assert r_gift.content == b"GIFT_WAV"

    r_like = client.get("/api/preview/general/user_like")
    assert r_like.status_code == 200
    assert r_like.headers["content-type"].startswith("audio/ogg")
    assert r_like.content == b"LIKE_OGG"


def test_clip_entry_and_single_segment_compat(tmp_path) -> None:
    import json

    bundles = tmp_path / "bundles"
    bdir = bundles / "v-compat"
    (bdir / "clips").mkdir(parents=True)
    (bdir / "clips" / "m.mp3").write_bytes(b"MUSIC")
    _write_manifest(
        bdir,
        "v-compat",
        [
            {
                "clip_id": "bgm-compat",
                "media": "clips/m.mp3",
                "clip_type": "music",
                "clip_phase": "bgm",
                "duration_ms": 9000,
            }
        ],
    )
    (bundles / "active_bundle.json").write_text(
        json.dumps({"bundle_version": "v-compat"}), encoding="utf-8"
    )
    client = _offline_client(bundles)

    listing = S.assert_ok(client.get("/api/preview/clips"))["data"]
    assert listing["clip_count"] == 1
    entry = listing["clips"][0]
    assert entry["url"] == "/api/preview/v-compat/bgm-compat"
    assert entry["clip_type"] == "music"
    assert entry["clip_phase"] == "bgm"
    assert entry["duration_ms"] == 9000
    assert entry["mime_type"] == "audio/mpeg"

    # Backward-compatible single-segment URL still streams
    single = client.get("/api/preview/bgm-compat")
    assert single.status_code == 200
    assert single.content == b"MUSIC"
    assert single.headers["content-type"].startswith("audio/mpeg")


def test_general_audio_map_priority_three_fallback(tmp_path) -> None:
    from console.shell import create_app

    bundles = tmp_path / "bundles"
    bundles.mkdir(parents=True)
    mapped_audio = tmp_path / "custom_thanks.mp3"
    mapped_audio.write_bytes(b"MAPPED_THANKS_MP3")
    invalid_suffix = tmp_path / "bad.txt"
    invalid_suffix.write_bytes(b"NOT_AUDIO")

    policy = {
        "bundles_dir": str(bundles),
        "general_audio_map": {
            "custom_thanks": str(mapped_audio),
            "bad_ext": str(invalid_suffix),
            "missing": str(tmp_path / "does_not_exist.mp3"),
        },
    }
    assert preview._resolve_general_audio(policy, "custom_thanks") == mapped_audio.resolve()
    assert preview._resolve_general_audio(policy, "bad_ext") is None
    assert preview._resolve_general_audio(policy, "missing") is None

    client = TestClient(create_app(policy=policy))
    resp = client.get("/api/preview/general/custom_thanks")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("audio/mpeg")
    assert resp.content == b"MAPPED_THANKS_MP3"
    assert client.get("/api/preview/general/bad_ext").status_code == 404
    assert client.get("/api/preview/general/missing").status_code == 404
