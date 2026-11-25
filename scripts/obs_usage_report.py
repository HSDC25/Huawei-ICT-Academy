#!/usr/bin/env python3
"""只读：打印两个 OBS 桶的容量构成，用来核对配额闸报的数字。

用途（2026-11-25）：
    站点提示「已用 16.9 GB，超过 10 GB 拦截阈值」，但控制台两个桶加起来不到 2 GB。
    这个脚本不删任何东西，只把 obsutil 的真实统计口径打出来：

        uv run python scripts/obs_usage_report.py
        uv run python scripts/obs_usage_report.py --json

输出分三层：
    1. 每个桶的总大小（官方 `ls -du -limit=0`，与配额闸同一口径）
    2. 每个已知前缀（input/ output/ done/）的大小，定位是哪类产物在涨
    3. `obsutil stat` 原始输出，看对象数、存储类型、是否含历史版本

常见对不上号的三种原因（脚本会给出判定提示）：
    - 控制台「存储用量」按天更新，刚跑完的大批量产物还没体现；
    - 桶开了版本控制：覆盖写会保留历史版本，`ls` 只看到当前版本；
    - 有未完成的分片上传（碎片）：对象列表里看不到，但仍占容量。

清理请手工执行，脚本不会替你删：
    obsutil rm obs://<bucket>/<prefix> -r -f        # 先在小前缀上试
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# 允许直接 `python scripts/obs_usage_report.py`（把仓库根加入 sys.path）
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import obs  # noqa: E402
from app.config import settings  # noqa: E402

PREFIXES = ("", "input/", "output/", "done/", "frames/")
GB = 1024 ** 3


def _human(num: int | None) -> str:
    if num is None:
        return "取不到（已跳过，不会误拦）"
    if num >= GB:
        return f"{num / GB:.2f} GB"
    if num >= 1024 ** 2:
        return f"{num / 1024 ** 2:.1f} MB"
    return f"{num} B"


def _run(*args: str) -> tuple[int, str]:
    result = obs._obsutil(*args, timeout=180)
    text = f"{result.stdout or ''}\n{result.stderr or ''}".strip()
    return result.returncode, text


def _usage(uri: str) -> tuple[int | None, str]:
    """官方口径：ls -du 只回总大小；raw 优先，拿不到再人读格式。"""
    for extra in (("-bf=raw",), ()):
        rc, text = _run("ls", uri, "-du", "-limit=0", *extra)
        if rc == 0:
            parsed = obs._parse_obs_total_size(text)
            if parsed is not None:
                return parsed, text.strip().splitlines()[-1] if text.strip() else ""
    return None, ""


def _stat(bucket: str) -> str:
    rc, text = _run("stat", f"obs://{bucket}")
    return text if rc == 0 else f"(stat 失败) {text[:200]}"


def collect() -> dict:
    buckets = list(dict.fromkeys(
        b for b in (settings.obs_bucket_upload, settings.obs_bucket_done) if b
    ))
    report: dict = {
        "quota": {
            "block_mb": settings.obs_block_mb,
            "quota_mb": settings.obs_quota_mb,
        },
        "buckets": {},
    }
    for bucket in buckets:
        total, line = _usage(f"obs://{bucket}")
        prefixes = {}
        for prefix in PREFIXES:
            if not prefix:
                continue
            size, _ = _usage(f"obs://{bucket}/{prefix}")
            if size is not None:
                prefixes[prefix] = size
        report["buckets"][bucket] = {
            "total_bytes": total,
            "total_human": _human(total),
            "matched_line": line,
            "prefix_bytes": prefixes,
            "stat": _stat(bucket),
        }
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="OBS 桶容量只读诊断")
    parser.add_argument("--json", action="store_true", help="输出 JSON，便于贴给他人")
    args = parser.parse_args()

    report = collect()
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if not report["buckets"]:
        print("未配置 OBS_BUCKET / OBS_BUCKET_UPLOAD / OBS_BUCKET_DONE，无法统计。")
        print("请先 `source /tmp/hw_creds.sh` 或补全 .env 后再运行。")
        return 2

    block = settings.obs_block_mb * 1024 ** 2
    total = 0
    known = False
    print("=" * 68)
    print("OBS 容量构成（只读，未删除任何对象）")
    print("=" * 68)
    for bucket, info in report["buckets"].items():
        size = info["total_bytes"]
        if size is not None:
            total += size
            known = True
        print(f"\n桶 {bucket}")
        print(f"  总大小     : {info['total_human']}")
        if info["matched_line"]:
            print(f"  obsutil 行 : {info['matched_line']}")
        if info["prefix_bytes"]:
            print("  按前缀     :")
            for prefix, value in sorted(info["prefix_bytes"].items(), key=lambda kv: -kv[1]):
                print(f"    {prefix:<10} {_human(value)}")
        print("  stat 片段  :")
        for line in info["stat"].splitlines()[:12]:
            print(f"    {line}")

    print("\n" + "-" * 68)
    print(f"合计已用 : {_human(total) if known else '取不到（obsutil 不可用或输出无法解析）'}")
    print(f"拦截阈值 : {_human(block)}    总容量 : {_human(settings.obs_quota_mb * 1024 ** 2)}")
    if not known:
        print("结论     : 无法统计，本次配额闸会放行（不会误拦）。")
    elif total >= block:
        print("结论     : 超过阈值，新任务会被拒绝。先按上面最大的前缀清理。")
    else:
        print("结论     : 未超过阈值。若页面仍报超限，说明读到的是旧缓存/旧进程，重启后复测。")

    print(
        "\n对不上控制台时依次排查：\n"
        "  1) 控制台「存储用量」按天更新，刚产生的大批量产物可能还没显示；\n"
        "  2) 开过版本控制：覆盖写会累计历史版本，用 `obsutil ls -v` 看版本数；\n"
        "  3) 未完成的分片：`obsutil stat` 里的容量与对象数对不上时优先怀疑碎片。\n"
        "清理示例（请确认前缀后再执行）：\n"
        "  obsutil rm obs://<bucket>/output/ -r -f"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
