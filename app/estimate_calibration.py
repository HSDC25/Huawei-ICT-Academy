"""逐帧导出耗时预估——自适应校准（每帧编码墙钟秒数）。

背景：/api/estimate 的逐帧耗时预估用固定"单帧墙钟基准"(_FRAME_ENCODE_BASE_SEC=0.42s/帧)
折算；但实际 libjxl 是多线程编码、不同机器/负载下快慢差异很大，预估容易偏保守
（实测：标准档 7780 帧，预估 ~22.9min vs 实际 ~19.0min）。

做法：每次逐帧导出完成后，用真实测量回填该画质档的"每帧编码秒数"（指数滑动平均
EMA），/api/estimate 优先使用校准值；首次无数据时回退到模型默认值（base*factor）。
状态持久化到 data/estimate_calibration.json（可用环境变量 ESTIMATE_CALIBRATION_PATH 覆盖）。

线程安全：读/写均加锁；写采用临时文件 + os.replace 原子替换。
"""
from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path

_log = logging.getLogger("bukaopu.estimate_calibration")

_LOCK = threading.Lock()
# 新样本权重：越大越快贴合最近一次实测，越小越平滑。0.4 折中。
_ALPHA = 0.4


def _path() -> Path:
    override = os.getenv("ESTIMATE_CALIBRATION_PATH", "").strip()
    if override:
        return Path(override)
    # app/estimate_calibration.py -> 项目根/data/estimate_calibration.json
    return Path(__file__).resolve().parent.parent / "data" / "estimate_calibration.json"


def _load() -> dict:
    try:
        with open(_path(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def get_rate(tier: str) -> float | None:
    """返回该画质档实测每帧编码秒数(EMA)；无有效数据返回 None。"""
    tier = str(tier or "").strip().lower()
    if not tier:
        return None
    with _LOCK:
        data = _load()
    entry = data.get(tier)
    raw = entry.get("rate") if isinstance(entry, dict) else entry
    try:
        rate = float(raw)
    except Exception:
        return None
    return rate if rate > 0 else None


def record(tier: str, seconds_per_frame: float) -> float | None:
    """用一次实测的"每帧编码秒数"回填(EMA 平滑)，返回更新后的 rate。"""
    tier = str(tier or "").strip().lower()
    try:
        spf = float(seconds_per_frame)
    except Exception:
        return None
    if not tier or spf <= 0:
        return None
    with _LOCK:
        data = _load()
        entry = data.get(tier)
        old_rate = None
        if isinstance(entry, dict):
            old_rate = entry.get("rate")
            prev_n = int(entry.get("n", 0) or 0)
        elif isinstance(entry, (int, float)):
            old_rate = entry
            prev_n = 1
        else:
            prev_n = 0
        try:
            old_rate = float(old_rate) if old_rate is not None else None
        except Exception:
            old_rate = None
        if old_rate and old_rate > 0:
            new_rate = old_rate * (1 - _ALPHA) + spf * _ALPHA
        else:
            new_rate = spf
        data[tier] = {"rate": round(new_rate, 6), "n": prev_n + 1}
        p = _path()
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(p.suffix + ".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, p)
        except Exception as exc:  # noqa: BLE001
            # 写不进去不影响本次返回值（内存里的 new_rate 仍然有效），但必须留痕：
            # 静默吞掉会让"预估一直偏保守"变成查不出原因的问题（校准值从没落盘）。
            _log.warning("校准值写入 %s 失败，本轮仅内存生效：%s", p, exc)
    return new_rate
