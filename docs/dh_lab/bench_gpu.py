#!/usr/bin/env python3
"""
通用 GPU 压测采集器 —— 在 Windows 4060 机器上运行。

用法:
  python bench_gpu.py --name flashhead_lite_512 \
      --cmd "python bench_payload_flashhead.py --steps 200" \
      --warmup 20 --measure 120 --out bench_out/flashhead_512.json

做什么:
  1. 执行 --cmd 指定的子进程
  2. 同时以 100ms 间隔采样 nvidia-smi 的显存 / 利用率 / 功耗 / 温度
  3. 统计峰值显存、平均显存、p95 利用率
  4. 输出 JSON 结果，供 Mac 端汇总

注意:
  - 子进程退出后仍继续采样 2 秒，捕捉显存释放过程
  - 若 --cmd 失败，仍输出 JSON，并记录 returncode / stderr 尾部
"""
import argparse
import json
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

try:
    import psutil  # 可选；缺失时只看 GPU
except ImportError:
    psutil = None


def sample_gpu(stop_evt, rows, interval=0.1):
    query = (
        "index,memory.used,memory.total,utilization.gpu,power.draw,temperature.gpu"
    )
    cmd = [
        "nvidia-smi",
        f"--query-gpu={query}",
        "--format=csv,noheader,nounits",
        f"-lms={int(interval * 1000)}",
    ]
    proc = None
    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True
        )
        assert proc.stdout is not None
        while not stop_evt.is_set() and proc.poll() is None:
            line = proc.stdout.readline()
            if not line:
                break
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < 6:
                continue
            try:
                rows.append(
                    {
                        "t": round(time.time(), 3),
                        "idx": int(parts[0]),
                        "vram_mb": float(parts[1]),
                        "vram_total_mb": float(parts[2]),
                        "gpu_util": float(parts[3]),
                        "power_w": float(parts[4]),
                        "temp_c": float(parts[5]),
                    }
                )
            except ValueError:
                continue
    except FileNotFoundError:
        rows.append({"error": "nvidia-smi not found in PATH"})
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()


def pct(sorted_vals, p):
    if not sorted_vals:
        return None
    i = min(len(sorted_vals) - 1, max(0, int(len(sorted_vals) * p)))
    return sorted_vals[i]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--cmd", required=True)
    ap.add_argument("--warmup", type=int, default=20, help="预热秒数")
    ap.add_argument("--measure", type=int, default=120, help="测量秒数上限")
    ap.add_argument("--interval", type=float, default=0.1)
    ap.add_argument("--out", default="bench_out/result.json")
    ap.add_argument("--tag", default="")
    args = ap.parse_args()

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)

    rows = []
    stop_evt = threading.Event()
    sampler = threading.Thread(
        target=sample_gpu, args=(stop_evt, rows, args.interval), daemon=True
    )
    sampler.start()
    time.sleep(1)

    started = time.time()
    proc = subprocess.Popen(
        args.cmd,
        shell=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        stdout, stderr = proc.communicate(timeout=args.warmup + args.measure + 60)
        timed_out = False
    except subprocess.TimeoutExpired:
        proc.kill()
        stdout, stderr = proc.communicate()
        timed_out = True
    wall = time.time() - started

    time.sleep(2)
    stop_evt.set()
    sampler.join(timeout=5)

    vram = [r["vram_mb"] for r in rows if "vram_mb" in r]
    util = sorted(r["gpu_util"] for r in rows if "gpu_util" in r)
    power = sorted(r["power_w"] for r in rows if "power_w" in r)
    temp = sorted(r["temp_c"] for r in rows if "temp_c" in r)

    result = {
        "name": args.name,
        "tag": args.tag,
        "timestamp": datetime.now().isoformat(),
        "cmd": args.cmd,
        "returncode": proc.returncode,
        "timed_out": timed_out,
        "wall_seconds": round(wall, 2),
        "samples": len(rows),
        "gpu": {
            "peak_vram_mb": max(vram) if vram else None,
            "avg_vram_mb": round(sum(vram) / len(vram), 1) if vram else None,
            "vram_total_mb": rows[0].get("vram_total_mb") if rows else None,
            "util_p50": pct(util, 0.5),
            "util_p95": pct(util, 0.95),
            "power_p95_w": pct(power, 0.95),
            "temp_max_c": max(temp) if temp else None,
        },
        "host": {
            "platform": sys.platform,
            "cpu_count": psutil.cpu_count() if psutil else None,
        },
        "payload_stdout_tail": stdout[-4000:],
        "payload_stderr_tail": stderr[-4000:],
    }
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if proc.returncode == 0 and not timed_out else 1


if __name__ == "__main__":
    raise SystemExit(main())
