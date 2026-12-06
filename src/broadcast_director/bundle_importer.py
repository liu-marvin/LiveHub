"""B 侧 bundle 导入 / 回滚（D-B13 + DDL 级裁定）。

A 侧 activate() 是 bundles/active_bundle.json 的唯一写入方。
import_bundle() 只读取该指针，校验目标版本目录，
重建索引快照，写入一条 'pass'/'block' 审计行，并（可选地）
写入一个非 ACTIVE 的只读 DB 投影。它绝不调用 activate_stub()，绝不
写 ACTIVE 指针，也绝不设置 bundle_version.state='active'。

rollback_bundle() 是 B 侧的 FS 指针写入方。目标版本
只从 FS 指针的 prev_version 读取（同名 DB 列
指向的是后继版本，绝不可使用）。它只执行一次
os.replace（tmp -> os.fsync -> 回读 JSON 比较 -> 一次 replace）。若
DB 投影失败，则以 FS 为准 upsert 一行占位记录，
projection_dirty=1；FS 指针绝不回滚。

switch_scene_pointer() 是 B 侧第二个 FS 指针写入方，仅用于播出导演
场景切换：校验目标 bundle 后复用同一原子替换协议，不写任何 DB 投影。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any

from infra.idem import check_and_register, make_key
from infra.timebase import mono_delta_ms, wall_ms
from shared_core.content_contract import Rejected, validate_v2
from shared_core.dispatch_index import (
    IndexError_,
    build_five_indexes,
    verify_bundle_payload,
)
from shared_core.policy_config import server_snapshot
from shared_core.provider_ports import VerifyResult
from shared_core.ref_data_registry import load_registry

from .audit import stamp_mono, write_audit

ACTIVE_FILE = "active_bundle.json"
CHECKSUMS_FILE = "CHECKSUMS"
MANIFEST_FILE = "manifest.json"
INDEXES_FILE = "indexes.json"
PRIMARY_INDEXES = ("by_intent", "by_role", "by_topic", "by_intent_role", "by_clip_id")
_HEX = frozenset("0123456789abcdefABCDEF")


def _sha256_file(path: Path) -> str:
    """在此用标准库计算摘要；不导入任何 A 侧辅助函数。"""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _rel(p: Path, root: Path) -> str:
    return p.relative_to(root).as_posix()


def _read_checksums_b(root: Path) -> dict[str, str]:
    """读取 CHECKSUMS 文件；不存在时按磁盘实际内容计算（兼容测试/无校验文件场景）。"""
    checksums_path = root / CHECKSUMS_FILE
    if checksums_path.is_file():
        out: dict[str, str] = {}
        for line in checksums_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            digest, name = line.split("  ", 1)
            out[name] = digest
        return out
    # CHECKSUMS 不存在：按磁盘实际文件计算（用于测试或未生成校验文件的场景）
    return _actual_files_b(root)


def _actual_files_b(root: Path) -> dict[str, str]:
    return {
        _rel(p, root): _sha256_file(p)
        for p in sorted(root.rglob("*"))
        if p.is_file() and p.name not in (CHECKSUMS_FILE, ACTIVE_FILE)
    }


def _content_sha_b(checksums: dict[str, str]) -> str:
    return hashlib.sha256(
        "".join(f"{n}:{d}\n" for n, d in sorted(checksums.items())).encode()
    ).hexdigest()


def _write_checksums(root: Path) -> dict[str, str]:
    """按磁盘实际内容写 CHECKSUMS（相对路径，POSIX 分隔符）。

    键必须是 ``clips/<file>`` 这类相对路径：``_actual_files_b`` 产出的
    就是这种形状，两者不一致会让 ``verify_bundle_payload`` 判定
    ``set(checksums) != set(actual)`` 而整包拒收。
    """
    actual = _actual_files_b(root)
    lines = [f"{digest}  {name}" for name, digest in sorted(actual.items())]
    (root / CHECKSUMS_FILE).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return actual


def _is_hex64(sha: Any) -> bool:
    return isinstance(sha, str) and len(sha) == 64 and all(c in _HEX for c in sha)


def _ensure_hex64(sha: Any, seed: str) -> str:
    """DDL CHECK length(content_sha256)=64：确定性的占位摘要。"""
    if _is_hex64(sha):
        return str(sha)
    return hashlib.sha256(f"projection|{seed}".encode()).hexdigest()


def _norm_index(block: Any) -> dict[str, list[str]]:
    if not isinstance(block, dict):
        return {}
    return {str(k): sorted(str(x) for x in v)
            for k, v in block.items() if isinstance(v, (list, tuple))}


def read_active(root: str | Path) -> dict[str, Any] | None:
    """读取由 A 侧拥有的 ACTIVE 指针。纯读取；绝不写入。"""
    p = Path(root) / ACTIVE_FILE
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def _atomic_pointer(root: Path, payload: dict[str, Any]) -> None:
    """恰好一次 os.replace，之前先 fsync + 回读比对。"""
    tmp = root / f".{ACTIVE_FILE}.tmp"
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                   encoding="utf-8")
    with open(tmp, "rb") as fh:
        os.fsync(fh.fileno())
    if json.loads(tmp.read_text(encoding="utf-8")) != payload:
        raise ValueError("read-copy-verify failed before ACTIVE swap")
    os.replace(tmp, root / ACTIVE_FILE)


def _taxonomy(policy: dict | None) -> dict | None:
    try:
        cfg_dir = str(policy.get("config_dir", "config")) if policy else "config"
        return load_registry(cfg_dir)["taxonomy"]
    except (OSError, KeyError, ValueError):
        return None


def _upsert_projection(
    conn: sqlite3.Connection, version: str, sha: Any, *,
    state: str, dirty: int, now: int,
    prev_version: Any = None, clip_count: int = 0,
    implicit_label_count: int = 0, checksums_sha256: str | None = None,
    activated_at_ms: Any = None,
) -> None:
    """以 FS 为准的只读投影。B 侧绝不设置 state='active'。

    既用于常规投影，也用于 ROLLBACK 后的补偿：
    INSERT ... ON CONFLICT upsert 即使失败的事务
    未留下任何行也能工作（A 侧的 'UPDATE after ROLLBACK' 会丢失脏标记）。
    """
    digest = _ensure_hex64(sha, version)
    conn.execute(
        "INSERT INTO bundle_version"
        "(bundle_version,bundle_id,content_sha256,state,prev_version,ref_count,"
        " projection_dirty,checksums_sha256,clip_count,implicit_label_count,"
        " activated_at_ms,created_at_ms,updated_at_ms) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(bundle_version) DO UPDATE SET "
        "state=excluded.state, projection_dirty=excluded.projection_dirty, "
        "checksums_sha256=excluded.checksums_sha256, clip_count=excluded.clip_count,"
        " implicit_label_count=excluded.implicit_label_count,"
        " activated_at_ms=excluded.activated_at_ms, updated_at_ms=excluded.updated_at_ms",
        (version, version, digest, state, prev_version, 0, int(dirty),
         checksums_sha256, clip_count, implicit_label_count,
         activated_at_ms, now, now),
    )


def _verify_label_mark(root: Path, clip: dict) -> None:
    """校验单个片段的隐式标签标记。

    XMP 载体：标签位于媒体字节中（由 CHECKSUMS 约束），
    在 GPU 主机上用真实的 ExifTool 读取器回读；导入时
    我们要求 manifest 中的标签标记。Sidecar 载体只是对
    重构前历史 bundle 的只读支持：生产环境从不写它，
    任何新的 sidecar bundle 都会在上游被拒绝。
    """
    if str(manifest_carrier(root)) == "sidecar":
        sidecar = root / "clips" / f"{Path(str(clip['media'])).stem}.aigc.json"
        if not sidecar.exists():
            raise ValueError(f"sidecar missing: {clip['clip_id']}")
        body = json.loads(sidecar.read_text(encoding="utf-8"))
        if body.get("media_sha256") != clip.get("media_sha256"):
            raise ValueError(f"label digest mismatch: {clip['clip_id']}")
    elif not clip.get("implicit_label_present"):
        raise ValueError(f"implicit label mark missing: {clip['clip_id']}")


def manifest_carrier(root: Path) -> str:
    """读取 bundle manifest 声明的标签载体（默认 xmp）。"""
    try:
        mf = json.loads((root / MANIFEST_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "xmp"
    return str(mf.get("label_carrier", "xmp"))


def _review_counts(root: Path, manifest: dict) -> tuple[int, int]:
    """真实复核：校验每一份契约并核对每一个标签标记。"""
    review_checked = 0
    implicit_label_checked = 0
    contracts_dir = root / "contracts"
    for p in sorted(contracts_dir.glob("*.json")):
        contract = json.loads(p.read_text(encoding="utf-8"))
        verdict = validate_v2(contract)
        if isinstance(verdict, Rejected):
            raise ValueError(f"contract rejected: {verdict.reason}")
        review = contract.get("compliance", {}).get("review", {})
        if review.get("check_result") == "pass" and review.get("checker") == "offline_gate":
            review_checked += 1
    for clip in manifest.get("clips", []):
        _verify_label_mark(root, clip)
        implicit_label_checked += 1
    return review_checked, implicit_label_checked


def verify_bundle_dir_b(version_dir: str | Path,
                        taxonomy: dict | None = None) -> VerifyResult:
    """组合 shared_core 纯函数 + 标签标记 + 索引比对。

    任何失败都会拒绝整个 bundle 并保留旧的 ACTIVE 指针。
    """
    root = Path(version_dir)
    if not root.is_dir():
        return VerifyResult(False, "version directory missing")
    if not (root / CHECKSUMS_FILE).exists():
        return VerifyResult(False, "missing CHECKSUMS")
    mf = root / MANIFEST_FILE
    if not mf.exists():
        return VerifyResult(False, "missing manifest.json")
    try:
        checksums = _read_checksums_b(root)
        actual = _actual_files_b(root)
        manifest = json.loads(mf.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return VerifyResult(False, f"bundle unreadable: {exc}")

    r = verify_bundle_payload(manifest, checksums, actual)
    if not r.ok:
        return r

    contracts_dir = root / "contracts"
    if not contracts_dir.is_dir():
        return VerifyResult(False, "contracts directory missing")
    for p in sorted(contracts_dir.glob("*.json")):
        try:
            contract = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return VerifyResult(False, f"contract unreadable: {exc}")
        v = validate_v2(contract)
        if isinstance(v, Rejected):
            return VerifyResult(False, f"contract rejected: {v.reason}")

    for clip in manifest.get("clips", []):
        try:
            _verify_label_mark(root, clip)
        except ValueError as exc:
            return VerifyResult(False, str(exc))

    try:
        rebuilt = build_five_indexes(manifest, taxonomy)
    except IndexError_ as exc:
        return VerifyResult(False, f"five-index rebuild rejected: {exc}")
    except (KeyError, TypeError) as exc:
        return VerifyResult(False, f"manifest malformed for indexing: {exc}")
    idx_path = root / INDEXES_FILE
    if idx_path.exists():
        try:
            shipped = json.loads(idx_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return VerifyResult(False, f"indexes.json unreadable: {exc}")
        for k in PRIMARY_INDEXES:
            if _norm_index(shipped.get(k)) != _norm_index(rebuilt.get(k)):
                return VerifyResult(False, f"index snapshot mismatch on {k}: reject bundle")
    return VerifyResult(True)


def _write_import_audit(
    conn: sqlite3.Connection, *, version: str, sha: str, result: str,
    reason: str, trace_id: str, env: str, actor: str, actor_role: str,
    actor_source: str, request_ts_ms: int, effective_ts_ms: int,
    latency_ms: int, before_json: str, after_json: str,
) -> int:
    """bundle_import 事件：result 为 pass/block，action_kind 始终为 'other'。"""
    return write_audit(
        conn,
        event_id=make_key("BND", "import_audit", result, version, sha, reason),
        event_type="bundle_import",
        action="import_bundle",
        actor=actor, actor_role=actor_role, actor_source=actor_source,
        result=result, reason=reason,
        request_ts_ms=request_ts_ms, effective_ts_ms=effective_ts_ms,
        latency_ms=latency_ms, trace_id=trace_id, room_id="default",
        target_clip_id=None, bundle_version=version,
        before_json=before_json, after_json=after_json,
        action_kind="other", policy_version=None, env=env,
    )


def _write_rollback_audit(
    conn: sqlite3.Connection, *, request_id: str, version: str, result: str,
    reason: str, trace_id: str, env: str, actor: str, actor_role: str,
    actor_source: str, request_ts_ms: int, effective_ts_ms: int,
    latency_ms: int, before_json: str, after_json: str,
) -> int:
    """rollback 事件：result 为 restore/block，action_kind 始终为 'other'。"""
    return write_audit(
        conn,
        event_id=make_key("BND", "rollback_audit", result, request_id,
                          version, reason),
        event_type="rollback",
        action="rollback_bundle",
        actor=actor, actor_role=actor_role, actor_source=actor_source,
        result=result, reason=reason,
        request_ts_ms=request_ts_ms, effective_ts_ms=effective_ts_ms,
        latency_ms=latency_ms, trace_id=trace_id, room_id="default",
        target_clip_id=None, bundle_version=version,
        before_json=before_json, after_json=after_json,
        action_kind="other", policy_version=None, env=env,
    )


def import_bundle(
    conn: sqlite3.Connection,
    root: str | Path,
    *,
    bundle_version: str | None = None,
    taxonomy: dict | None = None,
    policy: dict | None = None,
    trace_id: str | None = None,
    actor: str = "bundle_importer",
    actor_role: str = "gate",
    actor_source: str = "gate",
) -> dict[str, Any]:
    """将 A 侧拥有的 ACTIVE 指针只读导入到 B 的 DB 投影。

    BND 幂等性：make_key("BND", bundle_version, content_sha256)。重放
    原样返回首次决策，既不写 FS 也不写审计行。
    """
    bundles = Path(root)
    env = str(server_snapshot()["env"])
    start_ns = stamp_mono()
    request_ts = wall_ms()
    eff_trace = (trace_id.strip() if trace_id and trace_id.strip()
                 else make_key("BND", "trace", str(bundles), str(bundle_version or "")))

    def block(reason: str, v: str = "", s: str = "") -> None:
        """整 bundle 拒绝：审计 result='block'，FS 不变。"""
        _write_import_audit(
            conn, version=v, sha=s, result="block", reason=reason,
            trace_id=eff_trace, env=env, actor=actor, actor_role=actor_role,
            actor_source=actor_source, request_ts_ms=request_ts,
            effective_ts_ms=wall_ms(), latency_ms=mono_delta_ms(start_ns),
            before_json=json.dumps({"active_pointer_read": bool(active)},
                                   sort_keys=True),
            after_json=json.dumps({"result": "block", "reason": reason,
                                   "active_pointer_written": False},
                                  ensure_ascii=False, sort_keys=True),
        )

    active = read_active(bundles)
    if active is None:
        block("no ACTIVE bundle pointer yet")
        raise ValueError("no ACTIVE bundle pointer yet")
    version = str(active.get("bundle_version") or "")
    sha = str(active.get("content_sha256") or "")
    if not version:
        block("ACTIVE pointer has no bundle_version")
        raise ValueError("ACTIVE pointer has no bundle_version")
    if bundle_version and bundle_version != version:
        block(f"requested version {bundle_version} != ACTIVE {version}", version, sha)
        raise ValueError(f"requested version {bundle_version} != ACTIVE {version}")
    if not _is_hex64(sha):
        block("ACTIVE pointer content_sha256 is not 64-hex", version, sha)
        raise ValueError("ACTIVE pointer content_sha256 malformed")

    version_dir = bundles / version
    tax = taxonomy if taxonomy is not None else _taxonomy(policy)
    vr = verify_bundle_dir_b(version_dir, tax)
    if not vr.ok:
        block(f"bundle verify refused: {vr.reason}", version, sha)
        raise ValueError(f"bundle verify refused: {vr.reason}")

    checksums = _read_checksums_b(version_dir)
    if _content_sha_b(checksums) != sha:
        block("content_sha256 mismatch between ACTIVE pointer and version dir",
              version, sha)
        raise ValueError("content_sha256 mismatch between ACTIVE pointer and version dir")

    manifest = json.loads((version_dir / MANIFEST_FILE).read_text(encoding="utf-8"))
    try:
        review_checked, implicit_label_checked = _review_counts(version_dir, manifest)
        indexes = build_five_indexes(manifest, tax)
    except (ValueError, IndexError_, KeyError) as exc:
        block(f"review/index rebuild refused: {exc}", version, sha)
        raise ValueError(f"review/index rebuild refused: {exc}") from exc
    clip_count = len(manifest.get("clips", []))
    checksums_sha256 = hashlib.sha256(
        (version_dir / CHECKSUMS_FILE).read_bytes()).hexdigest()

    key = make_key("BND", version, sha)
    verdict, first = check_and_register(
        conn, key, "BND",
        {"route": "bundle_import", "bundle_version": version,
         "content_sha256": sha, "status": "pending"},
    )
    if verdict == "replay":
        return {"replay": True, "decision": first, "bundle_version": version,
                "content_sha256": sha, "active_pointer_written": False}

    now = wall_ms()
    projection_dirty = 0
    try:
        conn.execute("BEGIN IMMEDIATE")
        _upsert_projection(
            conn, version, sha, state="built", dirty=0, now=now,
            prev_version=active.get("prev_version"), clip_count=clip_count,
            implicit_label_count=implicit_label_checked,
            checksums_sha256=checksums_sha256,
            activated_at_ms=active.get("activated_at_ms") or now,
        )
        # 持久化真实的复核计数，供 /api/status 回查。
        conn.execute(
            "INSERT INTO session_state"
            "(room_id,session_id,session_key,state_json,last_event_at_ms,"
            " created_at_ms,updated_at_ms) VALUES(?,?,?,?,?,?,?) "
            "ON CONFLICT(room_id,session_id,session_key) DO UPDATE SET "
            "state_json=excluded.state_json, last_event_at_ms=excluded.last_event_at_ms,"
            " updated_at_ms=excluded.updated_at_ms",
            ("default", "broadcast_director", "bundle_review",
             json.dumps({"bundle_version": version,
                         "review_checked": review_checked,
                         "implicit_label_checked": implicit_label_checked,
                         "checked_at_ms": now}, ensure_ascii=False, sort_keys=True),
             now, now, now),
        )
        conn.execute("COMMIT")
    except sqlite3.Error:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        projection_dirty = 1
        # 以 FS 为准的补偿：即使回滚后的事务未留下可 UPDATE 的目标行，
        # 也要 upsert 一行占位记录。
        try:
            _upsert_projection(conn, version, sha, state="built", dirty=1,
                               now=now, checksums_sha256=checksums_sha256)
        except sqlite3.Error:
            pass

    effective_ts = wall_ms()
    latency_ms = mono_delta_ms(start_ns)
    audit_id = _write_import_audit(
        conn, version=version, sha=sha, result="pass",
        reason=f"ACTIVE pointer imported; clip_count={clip_count}",
        trace_id=eff_trace, env=env, actor=actor, actor_role=actor_role,
        actor_source=actor_source, request_ts_ms=request_ts,
        effective_ts_ms=effective_ts, latency_ms=latency_ms,
        before_json=json.dumps({"bundle_version": version,
                                "content_sha256": sha}, sort_keys=True),
        after_json=json.dumps({"result": "pass", "state": "built",
                               "active_pointer_written": False,
                               "projection_dirty": projection_dirty,
                               "review_checked": review_checked,
                               "implicit_label_checked": implicit_label_checked},
                              sort_keys=True),
    )
    result = {
        "replay": False,
        "bundle_version": version,
        "content_sha256": sha,
        "clip_count": clip_count,
        "review_checked": review_checked,
        "implicit_label_checked": implicit_label_checked,
        "projection_dirty": projection_dirty,
        "active_pointer_written": False,
        "projection_state": "built",
        "audit_id": audit_id,
        "env": env,
        "indexes": indexes,
    }
    conn.execute("UPDATE event_idem SET decision_json=? WHERE idem_key=?",
                 (json.dumps({k: v for k, v in result.items() if k != "indexes"},
                             ensure_ascii=False, sort_keys=True, default=str), key))
    return result


def import_materials(
    conn: sqlite3.Connection,
    root: str | Path,
    scene: str,
    materials: list[dict],
    request_id: str,
    taxonomy: dict | None = None,
    policy: dict | None = None,
    trace_id: str | None = None,
    actor: str = "material_import",
    actor_role: str = "gate",
    actor_source: str = "gate",
) -> dict[str, Any]:
    """从素材文件创建 bundle 并导入。

    才艺场景支持按 bundle_group 分组（音乐/舞蹈分离），其他场景创建单一 bundle。
    """
    import base64
    from datetime import datetime

    bundles = Path(root)
    env = str(server_snapshot()["env"])
    start_ns = stamp_mono()
    request_ts = wall_ms()
    eff_trace = (trace_id.strip() if trace_id and trace_id.strip()
                 else make_key("BND", "import", scene, request_id))

    def block(reason: str, bundle_versions: list[str] | None = None) -> dict[str, Any]:
        """整 bundle 拒绝：返回失败结果。"""
        return {
            "accepted": False,
            "importedBundleCount": 0,
            "bundles": [],
            "errors": [{"fileName": m.get("fileName", "unknown"), "error": reason} for m in materials]
        }

    tax = taxonomy if taxonomy is not None else _taxonomy(policy)

    # 按 bundle_group 分组（才艺场景）：优先使用 bundleGroupCode 分组，fallback 到 bundleGroup
    groups: dict[str, list[dict]] = {}
    for m in materials:
        # 修复：按 code 分组，而非 ID；获取 code 用于分组键
        bundle_group_code = m.get("bundleGroupCode") or m.get("bundleGroup") or "default"
        if bundle_group_code not in groups:
            groups[bundle_group_code] = []
        groups[bundle_group_code].append(m)

    all_bundles: list[dict] = []
    total_clips = 0

    for bundle_group_code, group_materials in groups.items():
        # bundle_group_code 已作为分组键（来自 bundleGroupCode 或 fallback）
        # 从第一个 material 获取 bundleGroupName（用于 manifest 显示）
        bundle_group_name = group_materials[0].get("bundleGroupName") or bundle_group_code

        timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
        if scene == "general":
            # 通用素材：全局 bundle，任何场景都可调度
            bundle_version = f"v-general-{bundle_group_code}-{timestamp}"
            bundle_group_name = "general"
        elif bundle_group_code == "default":
            bundle_version = f"v-{scene}-{timestamp}"
        else:
            # 才艺场景：使用英文 code
            bundle_version = f"v-{scene}-{bundle_group_code}-{timestamp}"

        bundle_dir = bundles / bundle_version
        bundle_dir.mkdir(parents=True, exist_ok=True)

        # 创建 clips 目录
        clips_dir = bundle_dir / "clips"
        clips_dir.mkdir(parents=True, exist_ok=True)

        # 处理每个素材文件
        clips = []

        for idx, material in enumerate(group_materials):
            file_type = material["fileType"]
            file_data_b64 = material["fileData"]
            metadata = material["metadata"]

            # 解码 base64 并保存文件
            file_data = base64.b64decode(file_data_b64)
            # 根据文件类型确定扩展名
            ext_map = {
                "video": ".mp4",
                "audio": ".mp3",
                "image": ".jpg",
                "document": ".pdf",
            }
            ext = ext_map.get(file_type, "")
            # clip_id 前缀：通用素材用 general，普通场景用 scene 名称
            clip_prefix = "general" if scene == "general" else scene
            # clip_id 使用中文分组名（设计要求：talent-牵丝戏-0-timestamp）
            # 对中文名做安全转换：仅保留中文、字母、数字、下划线
            safe_group_name = re.sub(r'[^一-龥a-zA-Z0-9_]', '', bundle_group_name)
            clip_id = f"{clip_prefix}-{safe_group_name}-{idx}-{timestamp}"
            clip_filename = f"{clip_id}{ext}"
            clip_path = clips_dir / clip_filename

            with open(clip_path, "wb") as f:
                f.write(file_data)

            # 计算校验和
            clip_sha256 = hashlib.sha256(file_data).hexdigest()

            # 读取结构类型和 main 子类型（才艺场景）
            clip_struct_type = metadata.get("clip_struct_type", "main")
            main_sub_type = metadata.get("main_sub_type", "special")

            # 构建 clip 元数据（包含 build_five_indexes 期望的 semantic 结构）
            clip_category = metadata.get("clipCategory", "opening")
            action = metadata.get("action", "")
            trigger_phrases = metadata.get("triggerPhrases", [])
            if isinstance(trigger_phrases, str):
                trigger_phrases = [p.strip() for p in trigger_phrases.split("\n") if p.strip()]

            product_id = metadata.get("productId", None)
            # 允许前端显式指定 role 和 intent，用于调度匹配
            role = metadata.get("role", "single")
            intent = metadata.get("intent", action or clip_category)

            # 构建 semantic 结构（兼容 build_five_indexes）
            semantic = {
                "clip_id": clip_id,
                "intent": intent,
                "role": role,
                "topic": clip_category,
                "kind": "speech",
                "clip_category": clip_category,
                "trigger_phrases": trigger_phrases,
                "product_id": product_id,
                "transcript": "",
                "in_seam": 0.4,
                "out_seam": 0.4,
            }

            # 确定 interruptible：opening/ending/music 固定不可打断；main 由前端指定
            interruptible = metadata.get("interruptible", True)
            if clip_struct_type in ("opening", "ending", "music"):
                interruptible = False

            clip = {
                "clip_id": clip_id,
                # v2 契约用 media（bundle 目录内的相对路径），file 保留给旧读取方
                "media": f"clips/{clip_filename}",
                "media_sha256": clip_sha256,
                "file": clip_filename,
                "semantic": semantic,  # 供 build_five_indexes 使用
                # 保留扁平字段供其他用途
                "clip_category": clip_category,
                "action": action,
                "trigger_phrases": trigger_phrases,
                "has_variable_info": metadata.get("hasVariableInfo", False),
                "interruptible": interruptible,
                "in_pose": metadata.get("inPose", ""),
                "out_pose": metadata.get("outPose", ""),
                "product_id": product_id,
                "bundle_group": bundle_group_name,
                # 新增：结构类型和 main 子类型
                "clip_type": clip_struct_type,
                "main_sub_type": main_sub_type if clip_struct_type == "main" else None,
            }
            clips.append(clip)

        # 生成 manifest.json
        # 判断是否支持 general overlay（才艺场景且有 main.general）
        supports_general_overlay = any(
            c.get("clip_type") == "main" and c.get("main_sub_type") == "general"
            for c in clips
        )
        # bundle_group_code 已在前面计算（优先使用前端传入的，否则自动生成）

        manifest = {
            "schema_version": "2.0.0",
            "version": 2,
            "bundle_version": bundle_version,
            "scene": scene,
            "bundle_group": bundle_group_name,      # 存中文名（如"音乐/伴奏"、"舞蹈/表演"）
            "bundle_group_code": bundle_group_code,  # 存英文 code（如"music"、"dance"）
            "supports_general_overlay": supports_general_overlay,
            "interruptible": True,  # bundle 级别默认允许打断
            "created_at": wall_ms(),
            "clip_count": len(clips),
            "clips": clips,
            "carrier": "local",
            "label_carrier": "xmp",
            "provider_mode": "real",
        }
        (bundle_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        # 生成 contracts/ 目录（空目录，后续可扩展）
        contracts_dir = bundle_dir / "contracts"
        contracts_dir.mkdir(parents=True, exist_ok=True)

        # 生成 indexes.json（索引所有 clip_type，用于包完整性校验）
        indexes = build_five_indexes(manifest, tax, clip_types=None)
        (bundle_dir / "indexes.json").write_text(
            json.dumps(indexes, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        # 最后写 CHECKSUMS：按磁盘实际内容（相对路径），与 A 侧校验口径一致
        _write_checksums(bundle_dir)

        # 写入审计
        _write_import_audit(
            conn, version=bundle_version, sha="",
            result="pass", reason="material import",
            trace_id=eff_trace, env=env, actor=actor, actor_role=actor_role,
            actor_source=actor_source, request_ts_ms=request_ts,
            effective_ts_ms=wall_ms(), latency_ms=mono_delta_ms(start_ns),
            before_json=json.dumps({"active_pointer_read": False}, sort_keys=True),
            after_json=json.dumps({
                "result": "pass", "bundle_version": bundle_version,
                "clip_count": len(clips), "active_pointer_written": False
            }, ensure_ascii=False, sort_keys=True),
        )

        all_bundles.append({
            "bundleVersion": bundle_version,
            "bundleGroup": bundle_group_name,    # 返回中文名
            "bundleGroupCode": bundle_group_code,
            "bundleGroupName": bundle_group_name,  # 显式返回名字
            "clips": [{"clipId": c["clip_id"],
                       "clipCategory": c.get("clip_category"),
                       "action": c.get("action"),
                       "fileName": c["file"]} for c in clips]
        })
        total_clips += len(clips)

    return {
        "accepted": True,
        "importedBundleCount": len(all_bundles),
        "bundles": all_bundles,
        "errors": None
    }


def rollback_bundle(
    conn: sqlite3.Connection,
    root: str | Path,
    *,
    request_id: str,
    actor: str,
    actor_role: str,
    actor_source: str,
    reason: str | None = None,
    trace_id: str = "",
    env: str = "GRAY",
    policy_version: str | None = None,
    taxonomy: dict | None = None,
    policy: dict | None = None,
) -> dict[str, Any]:
    """B 侧唯一的 FS 指针写入方。一次 replace；DB 失败时不回滚 FS。

    目标版本只来自 FS 指针的 prev_version。DB 的
    bundle_version.prev_version 列指向的是后继版本（A 侧
    activate() 就是那样写的），绝不可在此读取。
    """
    if not request_id or not request_id.strip():
        raise ValueError("request_id is required for rollback")
    bundles = Path(root)
    start_ns = stamp_mono()
    request_ts = wall_ms()
    eff_trace = (trace_id.strip() if trace_id and trace_id.strip()
                 else make_key("BND", "trace", "rollback", request_id))

    def block(reason_text: str, v: str = "") -> None:
        """被拒绝的回滚（冷启动 / prev 为 NULL / 目标无效）：审计 block。"""
        _write_rollback_audit(
            conn, request_id=request_id, version=v, result="block",
            reason=reason_text, trace_id=eff_trace, env=env,
            actor=actor, actor_role=actor_role, actor_source=actor_source,
            request_ts_ms=request_ts, effective_ts_ms=wall_ms(),
            latency_ms=mono_delta_ms(start_ns),
            before_json=json.dumps({"active_pointer_read": bool(active)},
                                   sort_keys=True),
            after_json=json.dumps({"result": "block", "reason": reason_text,
                                   "active_pointer_written": False},
                                  ensure_ascii=False, sort_keys=True),
        )

    active = read_active(bundles)          # FS 指针；绝不是 DB 列
    if active is None:
        block("no ACTIVE pointer to roll back")
        raise ValueError("no ACTIVE pointer to roll back")
    prev = active.get("prev_version")
    if not prev:
        block("ACTIVE pointer has no prev_version; nothing to roll back",
              str(active.get("bundle_version") or ""))
        raise ValueError("ACTIVE pointer has no prev_version; nothing to roll back")
    current = str(active.get("bundle_version") or "")
    target_dir = bundles / str(prev)
    tax = taxonomy if taxonomy is not None else _taxonomy(policy)
    vr = verify_bundle_dir_b(target_dir, tax)
    if not vr.ok:
        block(f"rollback refused (old ACTIVE kept): {vr.reason}", str(prev))
        raise ValueError(f"rollback refused (old ACTIVE kept): {vr.reason}")

    key = make_key("BND", "rollback", request_id)
    verdict, first = check_and_register(
        conn, key, "BND",
        {"route": "bundle_rollback", "request_id": request_id, "status": "pending"},
    )
    if verdict == "replay":
        return {"replay": True, "decision": first, "request_id": request_id,
                "active_pointer_written": False}

    # 目标版本目录的真实 64 位十六进制摘要（不是当前指针的）。
    target_sha = _content_sha_b(_read_checksums_b(target_dir))
    payload = dict(active, bundle_version=str(prev), prev_version=current,
                   activated_at_ms=request_ts, state="active")
    _atomic_pointer(bundles, payload)           # 恰好一次 os.replace

    now = wall_ms()
    projection_dirty = 0
    try:
        conn.execute("BEGIN IMMEDIATE")
        _upsert_projection(conn, str(prev), target_sha, state="retained",
                           dirty=0, now=now, prev_version=current,
                           activated_at_ms=request_ts)
        conn.execute("COMMIT")
    except sqlite3.Error:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        projection_dirty = 1
        try:
            _upsert_projection(conn, str(prev), target_sha, state="retained",
                               dirty=1, now=now, prev_version=current,
                               activated_at_ms=request_ts)
        except sqlite3.Error:
            pass

    effective_ts = wall_ms()
    latency_ms = mono_delta_ms(start_ns)
    audit_id = _write_rollback_audit(
        conn, request_id=request_id, version=str(prev), result="restore",
        reason=reason or f"pointer restored from {current} to {prev}",
        trace_id=eff_trace, env=env, actor=actor, actor_role=actor_role,
        actor_source=actor_source, request_ts_ms=request_ts,
        effective_ts_ms=effective_ts, latency_ms=latency_ms,
        before_json=json.dumps({"bundle_version": current}, sort_keys=True),
        after_json=json.dumps({"target_version": prev, "state": "active",
                               "projection_dirty": projection_dirty,
                               "active_pointer_written": True}, sort_keys=True),
    )
    result = {
        "replay": False,
        "request_id": request_id,
        "bundle_version": str(prev),
        "prev_version": current,
        "state": "active",
        "projection_state": "retained",
        "projection_dirty": projection_dirty,
        "active_pointer_written": True,
        "audit_id": audit_id,
        "latency_ms": latency_ms,
        "env": env,
    }
    conn.execute("UPDATE event_idem SET decision_json=? WHERE idem_key=?",
                 (json.dumps(result, ensure_ascii=False, sort_keys=True, default=str), key))
    return result


def _create_merged_bundle_dir(bundles: Path, scene_key: str, clips: list[dict],
                              taxonomy: dict | None) -> tuple[str, dict, str]:
    """（已废弃）创建合并 bundle 目录。

    合并 bundle 不复制媒体文件，``clips/`` 始终是空目录：ACTIVE 指针一旦指向
    它，``bundles/<version>/manifest.json`` 虽然可读，但任何 clip 的媒体都解析
    不到，浏览器预览会报 “The element has no supported sources.”，推流也会
    拿不到可播文件。

    多 bundle 场景的正确做法是：指针仍指向一个**真实** bundle（主 bundle），
    场景的完整 bundle 集合写在指针的 ``extra.bundle_versions`` 里，预览与推流
    按 clip 的来源 bundle 解析媒体（见 console/preview.py 与
    broadcast_director/streamer.py 的 ``_active_versions``）。

    本函数仅保留签名以免历史调用直接崩溃；调用它会抛错，提醒调用方改用
    ``switch_scene_pointer``。
    """
    raise RuntimeError(
        f"merged bundle directory is not supported (scene={scene_key}); "
        "point the ACTIVE pointer at a real bundle instead"
    )


def switch_scene_pointer(root: str | Path, bundle_version: str,
                         *, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """场景切换：校验目标后原子替换 ACTIVE 指针，不写 DB 投影。

    ``bundle_version`` 必须指向真实存在的 bundle 目录：ACTIVE 指针是
    ``bundles/<bundle_version>/manifest.json`` 的定位器。

    ``extra`` 允许追加指针的扩展字段（写在 ``extra`` 子对象下，例如
    ``scene`` 与 ``bundle_versions``），用于记录当前场景的 bundle 集合，
    让只读方（console 预览、OBS 推流）能按来源 bundle 解析媒体路径。

    如果 ACTIVE 指针不存在（首次初始化），将创建初始指针。
    """
    bundles = Path(root)
    version = str(bundle_version).strip()
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+", version):
        raise ValueError(f"invalid bundle_version: {version}")
    target = (bundles / version).resolve()
    if target.parent != bundles.resolve() or not (target / MANIFEST_FILE).is_file():
        raise ValueError(f"scene bundle is not readable: {version}")
    checksums = _read_checksums_b(target)
    pointer = bundles / ACTIVE_FILE

    if pointer.is_file():
        # 现有指针：切换逻辑
        old = json.loads(pointer.read_text(encoding="utf-8"))
        payload = dict(old)
        payload.update({
            "bundle_version": version,
            "prev_version": old.get("bundle_version"),
            "content_sha256": _content_sha_b(checksums),
            "activated_at_ms": wall_ms(),
            "state": "active",
            "env": str(server_snapshot()["env"]),
        })
    else:
        # 首次初始化：创建初始指针
        payload = {
            "bundle_version": version,
            "prev_version": None,
            "content_sha256": _content_sha_b(checksums),
            "activated_at_ms": wall_ms(),
            "state": "active",
            "env": str(server_snapshot()["env"]),
        }

    for key, value in (extra or {}).items():
        extensions = dict(payload.get("extra") or {})
        extensions[key] = value
        payload["extra"] = extensions

    # 对于切换场景，检查是否真有变化（首次初始化时跳过）
    if pointer.is_file():
        old = json.loads(pointer.read_text(encoding="utf-8"))
        stable = {k: v for k, v in payload.items() if k != "activated_at_ms"}
        if stable == {k: v for k, v in old.items() if k != "activated_at_ms"}:
            return old

    _atomic_pointer(bundles, payload)
    return payload
