#!/usr/bin/env python3
"""
资源包（Resource Bundle）—— 回答 Q2：内容系统最终交付什么？能否直接导入播出系统自动调度？

答案：交付一个自检过的目录包，不是一个 mp4 文件。
  content_out/bundle_20261127_001/
    manifest.json         包级清单：版本、生成时间、编码基线、切片数、总时长、AI标识约定
    clips/                成品视频（统一编码基线）
    contracts/            每条切片一个 ContentContract JSON（含语气/表情/动作/response_key）
    assets/               参考图、LOGO、背景素材
    CHECKSUMS.sha256      逐文件校验，防传输损坏/篡改

导入是原子的：
  1) 校验 CHECKSUMS -> 2) 校验每条合同 -> 3) 扫描 response_key 自动建调度索引
  -> 4) 写入 staging/ -> 5) 原子切换 active 指针 -> 6) 播出系统热加载，不用重启

关键：播出系统不需要人肉配规则。合同里 response_key="price:多少钱|价格"
      导入器自动把它翻译成关键词->切片映射。新增切片 = 丢进目录 = 自动生效。

启动: python3 resource_bundle.py
"""
import argparse
import hashlib
import json
import os
import shutil
import time
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional

from content_contract import ContentContract, ContractValidator, MediaSpec, SemanticSpec

BUNDLE_VERSION = "1.0"


@dataclass
class BundleManifest:
    version: str = BUNDLE_VERSION
    bundle_id: str = ""
    created_at: str = ""
    produced_by: str = ""
    clip_count: int = 0
    total_duration: float = 0.0
    encode_baseline: Dict[str, object] = field(default_factory=lambda: {
        "codec": "h264", "profile": "main", "width": 720, "height": 1280,
        "fps": 25, "gop": 50, "audio_codec": "aac", "audio_hz": 48000,
    })
    ai_label_required: bool = True
    scenes: List[str] = field(default_factory=list)


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class BundleBuilder:
    """内容系统在 QC 通过后调用：把一批成品切片打成可交付资源包。"""

    def __init__(self, contracts: List[ContentContract], out_root: str,
                 bundle_id: str = "", produced_by: str = "content_factory"):
        self.contracts = contracts
        self.out_root = out_root
        self.bundle_id = bundle_id or f"bundle_{time.strftime('%Y%m%d_%H%M%S')}"
        self.produced_by = produced_by
        self.root = os.path.join(out_root, self.bundle_id)
        self.validator = ContractValidator()

    def build(self) -> str:
        os.makedirs(os.path.join(self.root, "clips"), exist_ok=True)
        os.makedirs(os.path.join(self.root, "contracts"), exist_ok=True)
        os.makedirs(os.path.join(self.root, "assets"), exist_ok=True)

        manifest = BundleManifest(
            bundle_id=self.bundle_id,
            created_at=time.strftime("%Y-%m-%dT%H:%M:%S"),
            produced_by=self.produced_by,
        )
        accepted = []
        for c in self.contracts:
            errs = self.validator.validate(c)
            if errs:
                print(f"[SKIP] {c.semantic.clip_id}: {errs}")
                continue
            cid = c.semantic.clip_id
            with open(os.path.join(self.root, "contracts", f"{cid}.json"), "w", encoding="utf-8") as f:
                f.write(c.to_json())
            manifest.clip_count += 1
            manifest.total_duration += c.media.duration
            if c.semantic.scene not in manifest.scenes:
                manifest.scenes.append(c.semantic.scene)
            accepted.append(c)

        with open(os.path.join(self.root, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump(asdict(manifest), f, ensure_ascii=False, indent=2)

        # 逐文件校验：manifest + 每份合同 + 每个媒体文件（存在才写）
        sums = {}
        for dirpath, _, files in os.walk(self.root):
            for name in files:
                p = os.path.join(dirpath, name)
                rel = os.path.relpath(p, self.root)
                if name == "CHECKSUMS.sha256":
                    continue
                sums[rel] = sha256_file(p)
        with open(os.path.join(self.root, "CHECKSUMS.sha256"), "w", encoding="utf-8") as f:
            for rel, digest in sorted(sums.items()):
                f.write(f"{digest}  {rel}\n")

        print(f"[BUILD] {self.bundle_id}: {manifest.clip_count} 条切片, "
              f"{manifest.total_duration:.1f}s, {len(sums)} 个文件已校验")
        return self.root


class BundleImporter:
    """播出系统侧：扫描资源包 -> 校验 -> 自动建索引 -> 原子切换 active。"""

    def __init__(self, broadcast_root: str):
        self.broadcast_root = broadcast_root
        self.staging = os.path.join(broadcast_root, "staging")
        self.active_file = os.path.join(broadcast_root, "active_bundle.json")
        self.index_file = os.path.join(broadcast_root, "dispatch_index.json")
        os.makedirs(self.broadcast_root, exist_ok=True)
        os.makedirs(self.staging, exist_ok=True)

    # ---- 步骤 1：完整性校验 ------------------------------------------------
    def verify(self, bundle_root: str) -> List[str]:
        errs = []
        sums_file = os.path.join(bundle_root, "CHECKSUMS.sha256")
        if not os.path.exists(sums_file):
            return ["缺少 CHECKSUMS.sha256"]
        for line in open(sums_file, encoding="utf-8"):
            line = line.strip()
            if not line:
                continue
            digest, rel = line.split(None, 1)
            p = os.path.join(bundle_root, rel)
            if not os.path.exists(p):
                errs.append(f"文件缺失: {rel}")
            elif sha256_file(p) != digest:
                errs.append(f"校验失败: {rel}")
        mf = os.path.join(bundle_root, "manifest.json")
        if not os.path.exists(mf):
            errs.append("缺少 manifest.json")
        else:
            m = json.load(open(mf, encoding="utf-8"))
            if m.get("ai_label_required") is not True:
                errs.append("manifest 的 ai_label_required 必须为 true（合规硬要求）")
        return errs

    # ---- 步骤 2：自动建调度索引（核心：不用人肉配规则）--------------------
    def build_dispatch_index(self, bundle_root: str) -> Dict[str, object]:
        index: Dict[str, List[str]] = {"by_keyword": {}, "by_intent": {}, "by_kind": {}}
        contracts_dir = os.path.join(bundle_root, "contracts")
        for name in sorted(os.listdir(contracts_dir)):
            if not name.endswith(".json"):
                continue
            c = json.load(open(os.path.join(contracts_dir, name), encoding="utf-8"))
            sem = c.get("semantic", {})
            cid = sem.get("clip_id", name[:-5])
            rk = sem.get("response_key", "")
            if rk and ":" in rk:
                intent, kws = rk.split(":", 1)
                index["by_intent"].setdefault(intent, []).append(cid)
                for kw in [k.strip() for k in kws.split("|") if k.strip()]:
                    index["by_keyword"].setdefault(kw, []).append(cid)
            kind = sem.get("kind", "speech")
            index["by_kind"].setdefault(kind, []).append(cid)
        return index

    # ---- 步骤 3：原子导入 ---------------------------------------------------
    def import_bundle(self, bundle_root: str) -> Dict[str, object]:
        errs = self.verify(bundle_root)
        if errs:
            return {"ok": False, "errors": errs}

        bundle_id = os.path.basename(bundle_root.rstrip("/"))
        dest = os.path.join(self.staging, bundle_id)
        if os.path.exists(dest):
            shutil.rmtree(dest)
        shutil.copytree(bundle_root, dest)

        index = self.build_dispatch_index(dest)
        # 原子写索引：先 staging 临时文件，再 os.replace
        tmp = self.index_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(index, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.index_file)

        # 原子切换 active 指针：播出系统下次心跳读到新指针即热加载
        tmp = self.active_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"active_bundle": bundle_id, "staging_path": dest,
                       "loaded_at": time.strftime("%Y-%m-%dT%H:%M:%S")},
                      f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.active_file)

        return {"ok": True, "bundle_id": bundle_id,
                "keywords": len(index["by_keyword"]),
                "intents": len(index["by_intent"]),
                "clips": sum(len(v) for v in index["by_kind"].values())}


def make_sample_contracts() -> List[ContentContract]:
    def c(cid, intent, kws, tone, expr, action, kind="speech"):
        return ContentContract(
            media=MediaSpec(path=f"/clips/{cid}.mp4", duration=5.0),
            semantic=SemanticSpec(
                clip_id=cid, kind=kind, transcript=f"{cid} 口播文本",
                scene="studio_a", in_seam=0.4, out_seam=0.4,
                tone=tone, expression=expr, action=action,
                response_key=f"{intent}:{'|'.join(kws)}",
            ),
            produced_by="vidu_api", license="Vidu 商用授权",
        )
    return [
        c("price_v0", "price", ["多少钱", "价格", "几块"], "neutral", "focused", "point", "product"),
        c("price_v1", "price", ["多少钱", "价格", "贵吗"], "urgent", "focused", "hold_product", "product"),
        c("welcome_v0", "welcome", ["欢迎", "来了"], "warm", "smile", "wave"),
        c("welcome_v1", "welcome", ["新来的", "刚进"], "energetic", "excited", "wave"),
        c("thanks_v1", "thanks", ["谢谢", "感谢"], "energetic", "excited", "clap"),
        c("dance_mid", "gift", ["礼物", "嘉年华"], "energetic", "excited", "dance_mid", "dance"),
    ]


def demo():
    root = "/tmp/dh_bundle_demo"
    shutil.rmtree(root, ignore_errors=True)
    print("=== 资源包打包 -> 导入 -> 自动调度 dry-run ===\n")

    builder = BundleBuilder(make_sample_contracts(), root,
                            bundle_id="bundle_20261127_001", produced_by="content_factory")
    bundle_root = builder.build()

    print("\n1) 资源包目录结构：")
    for dirpath, dirs, files in os.walk(bundle_root):
        rel = os.path.relpath(dirpath, bundle_root)
        print(f"   {rel}/  dirs={dirs} files={files[:4]}")

    importer = BundleImporter(os.path.join(root, "broadcast"))
    print("\n2) 校验：", importer.verify(bundle_root) or "PASS")
    result = importer.import_bundle(bundle_root)
    print("\n3) 导入结果：", json.dumps(result, ensure_ascii=False))

    print("\n4) 自动生成的调度索引（播出系统不用人肉配规则）：")
    idx = json.load(open(importer.index_file, encoding="utf-8"))
    for kw, cids in idx["by_keyword"].items():
        print(f"   '{kw}' -> {cids}")
    print(f"\n   意图索引: {json.dumps(idx['by_intent'], ensure_ascii=False)}")
    print("\n5) 热加载指针：")
    print("   ", open(importer.active_file, encoding="utf-8").read().strip().replace("\n", " "))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.parse_args()
    demo()
