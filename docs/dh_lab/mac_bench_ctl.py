#!/usr/bin/env python3
"""
Mac M3 控制端 —— 通过 SSH 驱动 Windows 4060 机器跑压测并汇总报告。

设计原则:
  - Mac 只做编排和展示，一行 CUDA 代码都不跑
  - Windows 端路径用 Windows 风格，命令用 cmd /c 包裹
  - 结果 JSON 从 Windows scp 回 Mac，最终产出 Markdown 表格

前置:
  1. Windows 装 OpenSSH Server（设置 → 应用 → 可选功能 → OpenSSH 服务器）
  2. Mac 上 ssh 免密登录已配好（ssh-copy-id user@win-host）
  3. Windows 上 Python / conda 环境已激活并通过 --python 指定解释器绝对路径

用法:
  python3 mac_bench_ctl.py \
      --host 192.168.1.50 --user gpu --workdir D:\\dh_lab \
      --python D:\\miniconda3\\envs\\flashhead\\python.exe \
      --out bench_report.md
"""
import argparse
import json
import shlex
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path


def run(cmd, check=True):
    print("$", cmd if isinstance(cmd, str) else " ".join(shlex.quote(str(c)) for c in cmd))
    p = subprocess.run(
        cmd, shell=isinstance(cmd, str), capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if check and p.returncode != 0:
        raise RuntimeError(f"命令失败 ({p.returncode}): {p.stderr[-2000:]}")
    return p


def win_path(workdir, *parts):
    return "\\".join([workdir.rstrip("\\"), *parts])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", required=True)
    ap.add_argument("--user", required=True)
    ap.add_argument("--port", type=int, default=22)
    ap.add_argument("--workdir", default="D:\\dh_lab")
    ap.add_argument("--python", default="python")
    ap.add_argument("--out", default="bench_report.md")
    ap.add_argument("--skip-flashhead", action="store_true")
    ap.add_argument("--skip-mingtts", action="store_true")
    ap.add_argument("--ssh-opts", default="-o StrictHostKeyChecking=accept-new -o ConnectTimeout=10")
    args = ap.parse_args()

    prefix = f"ssh {args.ssh_opts} -p {args.port} {args.user}@{args.host}"
    scp_prefix = f"scp -P {args.port} {args.ssh_opts}"
    remote = lambda c: f'{prefix} "cmd /c {c}"'

    # 1. 探活 + 驱动版本
    probe = run(
        remote(
            "nvidia-smi --query-gpu=name,driver_version,memory.total "
            "--format=csv,noheader"
        ),
        check=False,
    )
    print("GPU:", probe.stdout.strip() or probe.stderr.strip())

    # 2. 同步脚本到 Windows（脚本本身已通过共享目录/git 维护时也可跳过）
    local_dir = Path(__file__).resolve().parent
    for name in [
        "bench_gpu.py",
        "bench_payload_flashhead.py",
        "bench_payload_mingtts.py",
    ]:
        run(
            f"{scp_prefix} {shlex.quote(str(local_dir / name))} "
            f"{args.user}@{args.host}:{win_path(args.workdir, name)}"
        )

    results = []
    py = args.python

    jobs = [
        {
            "key": "flashhead_lite_512",
            "skip": args.skip_flashhead,
            "payload": (
                f"{py} bench_payload_flashhead.py --height 512 --width 512 "
                "--frames 128 --steps 20 --warmup 2 "
                "--out bench_out/flashhead_512_payload.json"
            ),
            "gpu_name": "flashhead_lite_512",
            "measure": 180,
        },
        {
            "key": "flashhead_lite_256",
            "skip": args.skip_flashhead,
            "payload": (
                f"{py} bench_payload_flashhead.py --height 256 --width 256 "
                "--frames 128 --steps 20 --warmup 2 "
                "--out bench_out/flashhead_256_payload.json"
            ),
            "gpu_name": "flashhead_lite_256",
            "measure": 120,
        },
        {
            "key": "mingtts_q8",
            "skip": args.skip_mingtts,
            "payload": (
                f"{py} bench_payload_mingtts.py --gguf models/Ming-3.0-TTS-0.5B-Q8.gguf "
                "--repeat 30 --warmup 2 --out bench_out/mingtts_q8_payload.json"
            ),
            "gpu_name": "mingtts_q8",
            "measure": 120,
        },
    ]

    for job in jobs:
        if job["skip"]:
            continue
        print(f"\n=== 压测 {job['key']} ===")
        wrapper = (
            f"{py} bench_gpu.py --name {job['gpu_name']} "
            f"--cmd {shlex.quote(job['payload'])} "
            f"--measure {job['measure']} --out bench_out/{job['key']}.json"
        )
        # 先清理旧结果
        run(remote(f"del /q bench_out\\{job['key']}.json 2>nul"), check=False)
        p = run(remote(f"cd /d {args.workdir} && {wrapper}"), check=False)
        if p.returncode != 0:
            print("警告: 压测进程返回非零，仍尝试拉取结果:", p.stderr[-1000:])

        local_out = Path("bench_out") / f"{job['key']}.json"
        local_out.parent.mkdir(parents=True, exist_ok=True)
        pull = run(
            f"{scp_prefix} {args.user}@{args.host}:"
            f"{win_path(args.workdir, 'bench_out', job['key'] + '.json')} "
            f"{shlex.quote(str(local_out))}",
            check=False,
        )
        if pull.returncode == 0 and local_out.exists():
            results.append(json.loads(local_out.read_text(encoding="utf-8")))
        else:
            results.append(
                {"name": job["key"], "error": "结果拉取失败", "stderr": p.stderr[-1000:]}
            )

    # 3. 生成 Markdown
    lines = [
        "# 4060 8G 跨机压测报告",
        "",
        f"- 生成时间: {datetime.now().isoformat(timespec='seconds')}",
        f"- 控制端: macOS / M3（仅编排，不跑 CUDA）",
        f"- 算力端: {args.user}@{args.host}",
        f"- GPU: {probe.stdout.strip() or '未知'}",
        "",
        "| 项目 | 峰值显存(MB) | 平均显存(MB) | FPS / RTF | 首帧/首字(ms) | 判定 |",
        "| --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for r in results:
        gpu = r.get("gpu", {})
        payload_file = Path("bench_out") / f"{r.get('name')}_payload.json"
        perf = {}
        if payload_file.exists():
            perf = json.loads(payload_file.read_text(encoding="utf-8"))
        is_tts = "tts" in r.get("name", "")
        metric = f"RTF {perf.get('rtf', '?')}" if is_tts else f"FPS {perf.get('fps', '?')}"
        first = perf.get("avg_first_audio_ms") if is_tts else perf.get("first_warm_step_ms")
        peak = gpu.get("peak_vram_mb")
        verdict = "待填真实载荷后判定"
        if peak is not None and peak > 7800:
            verdict = "显存爆表，不可行"
        lines.append(
            f"| {r.get('name')} | {peak if peak is not None else '?'} | "
            f"{gpu.get('avg_vram_mb', '?')} | {metric} | "
            f"{round(first, 1) if isinstance(first, (int, float)) else '?'} | {verdict} |"
        )

    lines += [
        "",
        "## 判据",
        "",
        "- FlashHead Lite: 峰值显存 < 6500MB、FPS >= 25、首帧 < 3000ms",
        "- Ming TTS Q8: RTF < 0.5、峰值显存 < 2500MB、首字 < 1000ms",
        "- 两者显存之和必须 < 7500MB，否则只能分时复用",
        "",
        "## 原始数据",
        "",
    ]
    for r in results:
        lines += [f"### {r.get('name')}", "", "```json", json.dumps(r, ensure_ascii=False, indent=2)[:3000], "```", ""]

    out_path = Path(args.out)
    out_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n报告已写入: {out_path.resolve()}")


if __name__ == "__main__":
    main()
