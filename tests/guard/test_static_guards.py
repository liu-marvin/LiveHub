"""Seven static architecture guards: the compliant repo must PASS, and every
deliberately-illegal sample must be DETECTED (anti-false-green).

Run:
    PYTHONPATH=src .venv/bin/python -m pytest tests/guard -q
"""
from __future__ import annotations

import pytest

from tests.guard import ast_guards as G

ROOT = G.ROOT


# ---------------------------------------------------------------------------
# 1) The real repository must satisfy all seven guards (empty violation list).
# ---------------------------------------------------------------------------
@pytest.mark.guard
@pytest.mark.parametrize("guard_id", G.GUARD_IDS)
def test_compliant_repo_passes(guard_id: str) -> None:
    violations = G.check_guard(guard_id, ROOT)
    assert violations == [], f"{guard_id} FAILED on real repo:\n" + "\n".join(violations)


# ---------------------------------------------------------------------------
# 2) Anti-false-green: a guard that always returns [] must NOT pass. Each of
#    the seven in-memory violation mini-projects must be DETECTED.
# ---------------------------------------------------------------------------
@pytest.mark.guard
def test_self_test_detects_all_violation_samples() -> None:
    result = G.self_test()
    assert all(result.values()), f"guards did NOT detect their violation samples: {result}"
    assert set(result) == set(G.GUARD_IDS)


@pytest.mark.guard
@pytest.mark.parametrize("guard_id", G.GUARD_IDS)
def test_violation_sample_is_detected(guard_id: str) -> None:
    assert G.self_test()[guard_id], f"{guard_id} failed to detect its violation sample"


# ---------------------------------------------------------------------------
# 3) Source-level predicate assertions: crafted illegal strings are caught.
#    (Proves the detectors themselves, independent of any project layout.)
# ---------------------------------------------------------------------------
@pytest.mark.guard
def test_g1_import_blacklist_catches_subprocess() -> None:
    imports = G.collect_imports_from_source("import subprocess\nfrom fastapi import FastAPI\n")
    hits = G._banned_module_hits(imports, G.G1_BANNED_MODULES)
    assert {"subprocess", "fastapi"} <= set(hits)


@pytest.mark.guard
def test_g1_real_file_write_is_caught_but_str_replace_is_not() -> None:
    # real write: open(..., 'w') and Path.write_text -> flagged
    bad = G.find_banned_calls_from_source(
        'open("m.mp4", "wb").write(b"x")\nPath("y").write_text("z")\n'
        "subprocess.run(['ffmpeg'])\n"
    )
    assert bad, "file-write / subprocess calls must be flagged"
    # legitimate read + str.replace must NOT be flagged (variable_template.py)
    ok = G.find_banned_calls_from_source(
        'with open("config.yaml", encoding="utf-8") as fh:\n'
        "    data = json.load(fh)\n"
        'out = out.replace("{k}", "v")\n'
        "h = hashlib.sha256(b'x').hexdigest()\n"
    )
    assert ok == [], f"read-only / str.replace must be allowed, got: {ok}"


@pytest.mark.guard
def test_g2_b_side_torch_is_caught() -> None:
    imports = G.collect_imports_from_source("import torch\nfrom diffusers import X\n")
    hits = G._banned_module_hits(imports, G.G2_BANNED_MODULES)
    assert {"torch", "diffusers"} <= set(hits)


@pytest.mark.guard
def test_g3_cycle_is_detected_and_dag_is_clean() -> None:
    cyc = {"a": {"b"}, "b": {"a"}, "c": set()}
    assert G.assert_no_cycle(cyc), "a<->b cycle must be reported"
    dag = {"a": {"b"}, "b": {"c"}, "c": set()}
    assert G.assert_no_cycle(dag) == [], "chain DAG must be clean"


@pytest.mark.guard
def test_g4_pipeline_order_and_tokens() -> None:
    # label is NOT the last write_media -> order error
    bad_steps = (
        "PIPELINE_STEPS = (('render','write_media'),('label','write_media'),"
        "('transcode','write_media'),('checksums','read_only'))\n"
    )
    assert G.check_pipeline_order_source(bad_steps), "post-label write_media must fail"
    good_steps = (
        "PIPELINE_STEPS = (('render','write_media'),('transcode','write_media'),"
        "('label','write_media'),('verify_label','read_only'),"
        "('checksums','read_only'),('pack','read_only'),('activate','fs_pointer'))\n"
    )
    assert G.check_pipeline_order_source(good_steps) == []
    # -map_metadata token must be caught
    assert G.check_forbidden_tokens_source('subprocess.run(["ffmpeg","-map_metadata","-1",x])')
    # post-label forbidden call must be caught
    src = ("def build():\n"
           "    write_implicit_label(m, p, w, c)\n"
           "    subprocess.run(['ffmpeg', '-map_metadata', '-1', 'x', 'y'])\n")
    assert G.find_banned_calls_after_source(src, "write_implicit_label",
                                            G.G4_POST_LABEL_BANNED_CALLS)
    assert G.calls_after  # interface present


@pytest.mark.guard
def test_g5_identity_not_null() -> None:
    good = ("CREATE TABLE IF NOT EXISTS audit_event (\n"
            " actor TEXT NOT NULL, actor_role TEXT NOT NULL,\n"
            " actor_source TEXT NOT NULL, occurred_at INTEGER NOT NULL); -- @LIB ALL\n")
    assert G.check_identity_ddl_source(good) == []
    bad = good.replace("actor_source TEXT NOT NULL", "actor_source TEXT")
    errs = G.check_identity_ddl_source(bad)
    assert errs and any("actor_source" in e for e in errs)


@pytest.mark.guard
def test_g6_backfill_caught_but_dict_literal_allowed() -> None:
    bad = 'def f(c):\n    c["ai_label_required"] = c.get("ai_label_required") or True\n'
    assert G.find_ai_label_backfill_source(bad), "backfill must be flagged"
    bad2 = 'def f(c):\n    c["ai_label_required"] = 1\n'
    assert G.find_ai_label_backfill_source(bad2), "assign 1 must be flagged"
    # building a fresh contract with a dict literal True is legal (not a backfill)
    ok = 'def f():\n    return {"ai_label_required": True, "x": 1}\n'
    assert G.find_ai_label_backfill_source(ok) == []


@pytest.mark.guard
def test_g7_ascii_dirnames() -> None:
    assert G.check_ascii_dirname("content_factory")
    assert G.check_ascii_dirname("__pycache__")  # skipped tooling dir
    assert not G.check_ascii_dirname("中文目录")
    assert not G.check_ascii_dirname("slice 2")
