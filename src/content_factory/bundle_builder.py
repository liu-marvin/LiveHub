"""不可变 bundle + 固定的流水线顺序（T-13）。

PIPELINE_STEPS 是步骤顺序的唯一真相来源。`label` 必须是
最后一个写入媒体字节的步骤；其后的所有步骤都是只读或
FS 指针替换。任何 label 之后的转码 / 元数据剥离 / MD5 重写都会被
静态守卫拒绝，并在运行时通过摘要比对检测到。
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from shared_core.content_contract import Rejected, build_contract_v2, validate_v2
from shared_core.dispatch_index import build_five_indexes, verify_bundle_payload
from shared_core.manifest import build_manifest
from shared_core.policy_config import runtime_env
from shared_core.provider_ports import (
    LabeledMedia,
    MediaArtifact,
    Ports,
    Script,
    VerifyResult,
)
from shared_core.unified_spec import Spec

from .implicit_label import (
    build_label_payload,
    verify_label,
    write_implicit_label,
)
from .providers._ffmpeg import sha256_file

# （步骤名，种类）。kind：write_media | read_only | fs_pointer
PIPELINE_STEPS: tuple[tuple[str, str], ...] = (
    ("render", "write_media"),
    ("transcode", "write_media"),
    ("label", "write_media"),
    ("verify_label", "read_only"),
    ("checksums", "read_only"),
    ("pack", "read_only"),
    ("activate", "fs_pointer"),
)
ACTIVE_FILE = "active_bundle.json"
CHECKSUMS_FILE = "CHECKSUMS"

# 在 build() 中，只有这些调用可以出现在 write_implicit_label 之后。
POST_LABEL_READONLY_CALLS = frozenset({
    "verify_label", "sha256_file", "write_checksums", "chmod",
    "json_dump", "os_replace_pointer", "verify_bundle_payload",
})


def assert_pipeline_order() -> None:
    names = [n for n, _ in PIPELINE_STEPS]
    write_idx = [i for i, (_, k) in enumerate(PIPELINE_STEPS) if k == "write_media"]
    label_idx = names.index("label")
    if not write_idx or max(write_idx) != label_idx:
        raise AssertionError("T-13: label must be the LAST media-writing step")
    if any(k == "write_media" for _, k in PIPELINE_STEPS[label_idx + 1:]):
        raise AssertionError("T-13: media write after label")


@dataclass(frozen=True)
class JobRecord:
    clip_id: str
    script: Script
    media: MediaArtifact
    review: dict


@dataclass
class BundleResult:
    version: str
    path: Path
    checksums: dict[str, str]
    manifest: dict
    contracts: list[dict]
    indexes: dict
    label_report: list[dict]
    labeled: list[LabeledMedia] = field(default_factory=list)
    failed_clips: list[str] = field(default_factory=list)
    content_sha256: str = ""

    def to_dict(self) -> dict:
        return {
            "bundle_version": self.version,
            "clip_count": len(self.contracts),
            "content_sha256": self.content_sha256,
            "failed_clips": self.failed_clips,
        }


def _rel(p: Path, root: Path) -> str:
    return p.relative_to(root).as_posix()


def _dump(path: Path, obj: Any) -> None:
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")


def _version_for(batch_id: str, records: list[JobRecord], spec: Spec) -> str:
    seed = {
        "batch_id": batch_id, "profile": spec.profile,
        "clips": [[r.clip_id, r.media.sha256, r.script.text] for r in records],
    }
    digest = hashlib.sha256(json.dumps(seed, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return f"v-{batch_id.replace('-', '')[:8]}-{digest[:12]}"


def write_checksums(root: Path) -> dict[str, str]:
    """CHECKSUMS 覆盖每个真实文件（媒体、标签载体、契约、
    manifest、索引、标签报告），不包括自身和 ACTIVE 指针。"""
    files = {
        _rel(p, root): sha256_file(p)
        for p in sorted(root.rglob("*"))
        if p.is_file() and p.name not in (CHECKSUMS_FILE, ACTIVE_FILE)
    }
    (root / CHECKSUMS_FILE).write_text(
        "".join(f"{d}  {n}\n" for n, d in sorted(files.items())), encoding="utf-8"
    )
    return files


def read_checksums(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in (root / CHECKSUMS_FILE).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        digest, name = line.split("  ", 1)
        out[name] = digest
    return out


def build(records: list[JobRecord], registry: dict, ports: Ports, spec: Spec,
          bundles_dir: str | Path, batch_id: str, wall_ms: int,
          provider_mode: str = "real", readonly: bool = True) -> BundleResult:
    """render+transcode 已在 job_orchestrator 中完成。这里执行：
    label -> verify_label -> checksums -> pack。绝不 rmtree 已有的 staging。
    """
    assert_pipeline_order()
    root = Path(bundles_dir)
    root.mkdir(parents=True, exist_ok=True)
    staging = root / f".staging-{batch_id.replace('-', '')[:12]}"
    clips = staging / "clips"
    contracts_dir = staging / "contracts"
    clips.mkdir(parents=True, exist_ok=True)
    contracts_dir.mkdir(parents=True, exist_ok=True)

    version = _version_for(batch_id, records, spec)
    contracts: list[dict] = []
    reviews: dict[str, dict] = {}
    label_marks: dict[str, dict] = {}
    labeled_list: list[LabeledMedia] = []
    report_rows: list[dict] = []
    failed: list[str] = []

    for r in records:
        draft = {"contract_id": f"{r.clip_id}@2.0.0"}
        payload = build_label_payload(draft, r.media.sha256, wall_ms)
        try:
            labeled = write_implicit_label(r.media, payload, ports.label_writer, str(clips))
            vr = verify_label(labeled, ports.label_reader, draft, r.media.sha256)
            if not vr.ok:
                raise ValueError(vr.reason)
            contract = build_contract_v2(r.script, r.media, r.review, payload,
                                         registry, version, wall_ms)
            contract["media"]["path"] = f"clips/{Path(r.media.path).name}"
            v = validate_v2(contract)
            if isinstance(v, Rejected):
                raise ValueError(v.reason)
        except Exception as exc:
            failed.append(r.clip_id)
            report_rows.append({"clip_id": r.clip_id, "ok": False, "reason": str(exc)})
            continue

        _dump(contracts_dir / f"{r.clip_id}.json", contract)
        contracts.append(contract)
        reviews[r.clip_id] = r.review
        carrier = labeled.carrier  # 生产环境：真实 XMP 路径
        label_marks[r.clip_id] = {
            "present": True, "carrier": carrier,
            "label_sha256": sha256_file(labeled.label_path),
        }
        labeled_list.append(labeled)
        report_rows.append({"clip_id": r.clip_id, "ok": True,
                            "carrier": carrier, "digest": r.media.sha256,
                            "Label": 1})

    effective_carrier = labeled_list[0].carrier if labeled_list else "xmp"
    manifest = build_manifest(contracts, reviews, label_marks, version,
                              provider_mode, label_carrier=effective_carrier)
    indexes = build_five_indexes(manifest, registry["taxonomy"])
    _dump(staging / "manifest.json", manifest)
    _dump(staging / "indexes.json", indexes)
    _dump(staging / "label_verify_report.json", {
        "bundle_version": version, "provider_mode": provider_mode,
        "checked": len(report_rows), "passed": sum(1 for x in report_rows if x["ok"]),
        "rows": report_rows,
    })

    # 只读收尾：仅做哈希 / 校验 / 校验和。没有媒体写入入口。
    checksums = write_checksums(staging)
    content_sha = hashlib.sha256(
        "".join(f"{n}:{d}\n" for n, d in sorted(checksums.items())).encode()
    ).hexdigest()
    vr = verify_bundle_payload(manifest, checksums, checksums)
    if not vr.ok:
        raise ValueError(f"bundle verify failed: {vr.reason}")

    final = root / version
    if not final.exists():
        if readonly:
            for p in sorted(staging.rglob("*"), reverse=True):
                os.chmod(p, 0o444 if p.is_file() else 0o555)
        os.replace(staging, final)

    return BundleResult(version, final, checksums, manifest, contracts, indexes,
                        report_rows, labeled_list, failed, content_sha)


def verify_bundle_dir(version_dir: str | Path, ports: Ports | None = None) -> VerifyResult:
    """B 侧导入器复用此函数。任何失败 -> 拒绝整个 bundle。"""
    root = Path(version_dir)
    if not (root / CHECKSUMS_FILE).exists() or not (root / "manifest.json").exists():
        return VerifyResult(False, "missing CHECKSUMS or manifest")
    checksums = read_checksums(root)
    actual = {
        _rel(p, root): sha256_file(p)
        for p in sorted(root.rglob("*"))
        if p.is_file() and p.name not in (CHECKSUMS_FILE, ACTIVE_FILE)
    }
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    r = verify_bundle_payload(manifest, checksums, actual)
    if not r.ok:
        return r
    # XMP 载体：标签位于媒体字节内部，由导入器通过真实的
    # ExifTool 读取器回读。CHECKSUMS 已绑定媒体摘要。
    # Sidecar 仅是对重构前历史 bundle 的只读支持；
    # 生产环境从不写入它。
    carrier = str(manifest.get("label_carrier", "xmp"))
    if carrier == "sidecar":
        for clip in manifest["clips"]:
            sidecar = root / "clips" / f"{Path(clip['media']).stem}.aigc.json"
            if not sidecar.exists():
                return VerifyResult(False, f"sidecar missing: {clip['clip_id']}")
            body = json.loads(sidecar.read_text(encoding="utf-8"))
            if body.get("media_sha256") != clip["media_sha256"]:
                return VerifyResult(False, f"label digest mismatch: {clip['clip_id']}")
    return VerifyResult(True)


def _atomic_pointer(root: Path, payload: dict) -> None:
    tmp = root / f".{ACTIVE_FILE}.tmp"
    _dump(tmp, payload)
    with open(tmp, "rb") as fh:
        os.fsync(fh.fileno())
    if json.loads(tmp.read_text(encoding="utf-8")) != payload:
        raise ValueError("read-copy-verify failed before ACTIVE swap")
    os.replace(tmp, root / ACTIVE_FILE)  # 恰好一次 replace


def activate(conn: sqlite3.Connection, result: BundleResult,
             bundles_dir: str | Path, wall_ms: int) -> dict:
    """FS 是唯一权威。DB 投影失败 -> projection_dirty=1，
    绝不回滚 FS 指针。"""
    vr = verify_bundle_dir(result.path)
    if not vr.ok:
        raise ValueError(f"activate refused (old ACTIVE kept): {vr.reason}")
    root = Path(bundles_dir)
    active = root / ACTIVE_FILE
    prev = None
    if active.exists():
        prev = json.loads(active.read_text(encoding="utf-8")).get("bundle_version")
    payload = {
        "bundle_version": result.version,
        "prev_version": prev,
        "content_sha256": result.content_sha256,
        "activated_at_ms": wall_ms,
        "state": "active",
        "env": runtime_env(),
    }
    _atomic_pointer(root, payload)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE bundle_version SET state='superseded', prev_version=?, "
                     "updated_at_ms=? WHERE state='active'", (result.version, wall_ms))
        conn.execute(
            "INSERT INTO bundle_version"
            "(bundle_version,bundle_id,content_sha256,state,prev_version,ref_count,"
            " projection_dirty,checksums_sha256,clip_count,implicit_label_count,"
            " activated_at_ms,created_at_ms,updated_at_ms) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(bundle_version) DO UPDATE SET state='active',"
            " activated_at_ms=excluded.activated_at_ms, updated_at_ms=excluded.updated_at_ms",
            (result.version, result.version, result.content_sha256, "active", prev, 0, 0,
             hashlib.sha256(result.path.joinpath(CHECKSUMS_FILE).read_bytes()).hexdigest(),
             len(result.contracts), len(result.labeled), wall_ms, wall_ms, wall_ms),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        # 尽力补偿：FS 保持权威
        try:
            conn.execute("UPDATE bundle_version SET projection_dirty=1 WHERE bundle_version=?",
                         (result.version,))
        except sqlite3.Error:
            pass
    return payload


def rollback(conn: sqlite3.Connection, target_version: str,
             bundles_dir: str | Path, wall_ms: int) -> dict:
    root = Path(bundles_dir)
    target = root / target_version
    vr = verify_bundle_dir(target)
    if not vr.ok:
        raise ValueError(f"rollback refused: {vr.reason}")
    active = root / ACTIVE_FILE
    old = json.loads(active.read_text(encoding="utf-8"))
    payload = dict(old, bundle_version=target_version,
                   prev_version=old["bundle_version"], activated_at_ms=wall_ms)
    _atomic_pointer(root, payload)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE bundle_version SET state='superseded', updated_at_ms=? "
                     "WHERE state='active'", (wall_ms,))
        conn.execute("UPDATE bundle_version SET state='active', activated_at_ms=?, "
                     "updated_at_ms=? WHERE bundle_version=?",
                     (wall_ms, wall_ms, target_version))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
    return payload
