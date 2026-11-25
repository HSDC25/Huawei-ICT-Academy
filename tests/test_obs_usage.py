"""OBS 容量探测回归：只认官方汇总行，绝不在对象名里找大小。

2026-11-25 线上误报「已用 16.9 GB，超过 10 GB 拦截阈值」，但控制台两个桶
加起来不到 2 GB。根因有两层：

1. 探测用的是 `obsutil du`，华为云官方统计方式是 `ls -du`；`du` 的语义/输出
   在不同构建里并不一致。
2. 回退分支用 `ls -s` 后逐行抓"数字+单位"求和 —— 而华为 obsutil 的 `-s` 是
   **精简输出、只留对象名**，没有大小列。等于在对象名里找容量，随随便便就能
   拼出几个 GB 的数字，把正常提交拦死。

这里钉住三件事：官方汇总行能解析、非容量行不会被误解析、解析不出来时必须
返回 None（放行）而不是拿猜的数字拦截。
"""
from __future__ import annotations

import subprocess
from dataclasses import replace

import app.transcode_service as ts
from app import obs


# ── 官方输出格式 ────────────────────────────────────────────────────────
def test_parse_du_raw_bytes() -> None:
    """`-bf=raw` 输出纯字节，必须原样采用，不做单位换算。"""
    text = "[DU] Total bucket size: 18119393280\n"
    assert obs._parse_obs_total_size(text) == 18119393280


def test_parse_du_human_readable() -> None:
    text = "[DU] Total bucket size: 16.88GB"
    assert obs._parse_obs_total_size(text) == int(16.88 * 1024**3)


def test_parse_du_prefix_line() -> None:
    text = "[DU] Total prefix [input/] size: 990.85MB"
    assert obs._parse_obs_total_size(text) == int(990.85 * 1024**2)


def test_parse_ls_total_line_with_bytes() -> None:
    text = (
        "Object list:\n"
        "obs://b/a.png 2024-09-30T08:18:50Z 200B standard \"d41d8cd98f00b204e9800998ecf8427e\"\n"
        "Total size of bucket is: 200B\n"
        "Folder number is: 0\n"
        "File number is: 1\n"
    )
    assert obs._parse_obs_total_size(text) == 200


def test_total_line_without_size_is_not_parsed() -> None:
    """`Total number is: 1342` 含 total 但没有容量，不能当成 1342 字节。"""
    assert obs._parse_obs_total_size("Total number is: 1342") is None
    assert obs._parse_obs_total_size("") is None
    assert obs._parse_obs_total_size("Folder number is: 3") is None


# ── 旧实现的错误来源：ls -s 的对象名 ────────────────────────────────────
def test_simplified_object_names_are_never_summed_as_size() -> None:
    """`ls -s` 只有对象名；名字里出现「数字+GB」也不许算成容量。

    旧 `_sum_obs_listing_sizes` 会对这种行做正则：
    `obs://bucket/output/frame_20260101GB.png` → 20260101 GB（约 19 PB）。
    """
    stdout = (
        "Listing objects .\n"
        "obs://bucket/output/frame_20260101GB.png\n"
        "obs://bucket/output/clip_1080p.mp4\n"
        "obs://bucket/input/2026MB.bin\n"
    )
    assert obs._sum_object_line_bytes(stdout) is None
    assert obs._sum_object_line_bytes("") is None


def test_object_lines_sum_only_real_size_column() -> None:
    """标准对象行的 Size 列是纯字节，可以累加；文件名里的数字不参与。"""
    stdout = (
        "obs://bucket/output/frame_20260101GB.png 2024-09-30T08:18:50Z 1048576 "
        "standard \"d41d8cd98f00b204e9800998ecf8427e\"\n"
        "obs://bucket/output/clip_1080p.mp4 2024-09-30T08:19:50Z 2097152 "
        "standard \"796393c1eaf502ef56a85c2ceb640aea\"\n"
    )
    assert obs._sum_object_line_bytes(stdout) == 1048576 + 2097152


# ── 探测流程 ────────────────────────────────────────────────────────────
def _cp(args: list[str], rc: int, out: str = "", err: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args, rc, out, err)


def test_probe_prefers_official_ls_du(monkeypatch) -> None:
    """第一条命令必须是 `ls ... -du -limit=0 -bf=raw`，成功就不再往下试。"""
    calls: list[tuple[str, ...]] = []

    def fake_obsutil(*args, **kwargs):
        calls.append(args)
        return _cp(list(args), 0, "[DU] Total bucket size: 1234", "")

    monkeypatch.setattr(obs, "_obsutil", fake_obsutil)
    assert obs._probe_bucket_usage("bucket-a") == 1234
    assert calls == [("ls", "obs://bucket-a", "-du", "-limit=0", "-bf=raw")]


def test_probe_falls_back_when_raw_unsupported(monkeypatch) -> None:
    """老版本不认 -bf=raw 时，退回不带 raw 的 -du。"""
    calls: list[tuple[str, ...]] = []

    def fake_obsutil(*args, **kwargs):
        calls.append(args)
        if "-bf=raw" in args:
            return _cp(list(args), 1, "", "unknown option: -bf")
        return _cp(list(args), 0, "[DU] Total bucket size: 5GB", "")

    monkeypatch.setattr(obs, "_obsutil", fake_obsutil)
    assert obs._probe_bucket_usage("bucket-b") == 5 * 1024**3
    assert len(calls) == 2


def test_probe_returns_none_instead_of_guessing(monkeypatch) -> None:
    """输出解析不了时必须返回 None（配额闸放行），不能拿对象名拼出的数字拦截。"""
    def fake_obsutil(*args, **kwargs):
        if "-du" in args:
            return _cp(list(args), 0, "Listing objects .\n", "")
        return _cp(list(args), 0, "obs://b/output/frame_20260101GB.png\n", "")

    monkeypatch.setattr(obs, "_obsutil", fake_obsutil)
    assert obs._probe_bucket_usage("bucket-c") is None


def test_probe_runs_have_long_enough_timeout(monkeypatch) -> None:
    """桶大时 -du 也慢，超时不能沿用 90s 以外的短值。"""
    seen: list[int] = []

    def fake_obsutil(*args, **kwargs):
        seen.append(kwargs.get("timeout", 0))
        return _cp(list(args), 0, "[DU] Total bucket size: 1", "")

    monkeypatch.setattr(obs, "_obsutil", fake_obsutil)
    obs._probe_bucket_usage("bucket-d")
    assert seen and seen[0] >= 180


# ── 配额汇总 ────────────────────────────────────────────────────────────
def test_quota_sums_distinct_buckets_with_breakdown(monkeypatch) -> None:
    monkeypatch.setattr(ts, "settings", replace(
        ts.settings,
        obs_bucket_upload="up-bucket", obs_bucket_done="done-bucket",
        obs_block_mb=10 * 1024, obs_quota_mb=20 * 1024,
    ))
    usage = {"up-bucket": 1 * 1024**3, "done-bucket": 10 * 1024**3}
    monkeypatch.setattr(ts, "bucket_usage_bytes", lambda name=None: usage.get(name))

    status = ts.obs_quota_status()
    assert status["used"] == 11 * 1024**3
    assert status["error"] and "up-bucket 1.00 GB" in status["error"]
    assert "done-bucket 10.00 GB" in status["error"], "报错必须给出分桶明细"


def test_quota_does_not_double_count_single_bucket(monkeypatch) -> None:
    """单桶部署（上传桶=成品桶）只能算一次，否则用量凭空翻倍。"""
    monkeypatch.setattr(ts, "settings", replace(
        ts.settings,
        obs_bucket_upload="same-bucket", obs_bucket_done="same-bucket",
        obs_block_mb=10 * 1024, obs_quota_mb=20 * 1024,
    ))
    calls: list[str] = []

    def fake_usage(name=None):
        calls.append(name)
        return 6 * 1024**3

    monkeypatch.setattr(ts, "bucket_usage_bytes", fake_usage)
    status = ts.obs_quota_status()
    assert status["used"] == 6 * 1024**3
    assert len(calls) == 1
