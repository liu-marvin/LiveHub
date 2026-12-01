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
