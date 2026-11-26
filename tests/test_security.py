"""安全回归测试：覆盖 H-1/H-2/H-3(配置)/M-1/M-2/M-4/M-6/M-7/M-8。

测试不依赖真实 OBS、FFmpeg 或 MaaS；所有网络/子进程路径都被绕过。
"""
from __future__ import annotations

import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

import app.main as main_module
from app.config import Settings
from app.main import app
from app.models import ClipRequest, ImageResizeRequest, MediaInfo
from app.planner import normalize_plan
from app.security import (
    _safe_compare,
    _token_signature,
    issue_scoped_token,
    parse_scoped_token,
    sign_download,
    verify_download,
    verify_scoped_token,
)

SECRET = "unit-test-download-secret"
ACCESS = "unit-test-access-token"


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    test_settings = Settings(
        access_token=ACCESS,
        download_secret=SECRET,
        # P1-a 起默认「口令不直连，需换独立 session token」。
        # 本文件用例走的是旧共享口令模式，因此显式打开该开关；
        # 新行为（默认关闭 + 归属隔离）的用例见 tests/test_ownership.py。
        allow_shared_access_token=True,
        upload_dir=tmp_path,
        max_upload_mb=1,
        image_max_mb=1,
        rate_limit_plans_per_minute=9999,
        rate_limit_jobs_per_minute=9999,
    )
    monkeypatch.setattr(main_module, "settings", test_settings)
    main_module.active_sessions.clear()
    main_module._upload_sessions.clear()
    main_module.used_login_tickets.clear()
    yield TestClient(app)
    main_module.active_sessions.clear()
    main_module._upload_sessions.clear()
    main_module.used_login_tickets.clear()


def _headers(token: str = ACCESS) -> dict[str, str]:
    return {"X-Access-Token": token}


def _init(client: TestClient, size: int = 10, filename: str = "a.mp4"):
    return client.post(
        "/api/uploads/init",
        headers=_headers(),
        json={"filename": filename, "size_bytes": size, "content_type": "video/mp4"},
    )


# ── M-4: 非 ASCII 比较不抛异常 ─────────────────────────────────────────────
def test_safe_compare_non_ascii_returns_false():
    assert _safe_compare("中文口令", "access_token") is False
    assert _safe_compare("access_token", "中文口令") is False
    assert _safe_compare("same", "same") is True


# ── H-2 / M-8: token 格式、TTL 上限、jti ───────────────────────────────────
def test_scoped_token_normal_ttl_works():
    token = issue_scoped_token("session", SECRET, 3600)
    claims = parse_scoped_token(token, "session", SECRET)
    assert claims is not None
    assert claims[1] > int(time.time())
    assert verify_scoped_token(token, "session", SECRET) is True


def test_scoped_token_rejects_far_future_exp():
    far_future = int(time.time()) + 86400 * 365 * 73
    jti = "a" * 16
    token = f"{far_future}.{jti}.{_token_signature('session', far_future, jti, SECRET)}"
    assert parse_scoped_token(token, "session", SECRET) is None


def test_scoped_token_is_unique_per_issue():
    first = issue_scoped_token("session", SECRET, 3600)
    second = issue_scoped_token("session", SECRET, 3600)
    assert first != second
    assert parse_scoped_token(first, "session", SECRET) is not None
    assert parse_scoped_token(second, "session", SECRET) is not None


# ── M-7: 无密钥时下载默认拒绝 ─────────────────────────────────────────────
def test_verify_download_rejects_without_secret():
    assert verify_download("/path", "12345", "sig", "") is False


def test_verify_download_works_with_secret():
    signed = sign_download("/path", SECRET, ttl_seconds=300)
    query = parse_qs(urlparse(signed).query)
    assert verify_download("/path", query["exp"][0], query["sig"][0], SECRET) is True


# ── M-6: upload_id 格式校验 ───────────────────────────────────────────────
def test_upload_id_path_traversal_rejected():
    for model in (ImageResizeRequest, ClipRequest):
        with pytest.raises(ValidationError):
            model(upload_id="../../etc/passwd")  # type: ignore[arg-type]


def test_upload_id_slash_rejected():
    with pytest.raises(ValidationError):
        ImageResizeRequest(upload_id="x/../../output")


def test_upload_id_valid_hex_accepted():
    assert ImageResizeRequest(upload_id="abc123def4567890").upload_id == "abc123def4567890"


# ── M-1: MIME 与扩展名必须同类别 ─────────────────────────────────────────
def test_upload_type_mismatch_rejected():
    with pytest.raises(HTTPException) as exc:
        main_module._validate_upload_type("video/mp4", "evil.html")
    assert exc.value.status_code == 415
    # 视频 MIME + 图片扩展名也必须拒绝（修复前会通过）
    with pytest.raises(HTTPException):
        main_module._validate_upload_type("video/mp4", "evil.png")
    with pytest.raises(HTTPException):
        main_module._validate_upload_type("image/png", "evil.mp4")


def test_upload_type_match_accepted():
    main_module._validate_upload_type("video/mp4", "test.mp4")
    main_module._validate_upload_type("image/png", "logo.png")


def test_upload_type_empty_mime_uses_extension():
    main_module._validate_upload_type(None, "test.mp4")
    main_module._validate_upload_type(None, "logo.png")
    with pytest.raises(HTTPException):
        main_module._validate_upload_type(None, "evil.html")


# ── H-1: normalize_plan 对直连参数做 clamp ───────────────────────────────
def test_normalize_clamps_direct_transcode_params():
    media = MediaInfo(duration_seconds=10, width=3840, height=2160, size_mb=29)
    plan = normalize_plan(
        {
            "pipeline": [
                {"tool": "local.transcode", "params": {"max_size_mb": 999999}},
                {"tool": "local.thumbnail", "params": {"count": 1000000}},
            ]
        },
        "",
        media,
        mode="local",
    )
    steps = {step.tool: step for step in plan.pipeline}
    assert steps["local.transcode"].params["max_size_mb"] <= 4096
    assert steps["local.thumbnail"].params["count"] <= 120


# ── M-2: 分块上传大小/序号校验与失败清理 ─────────────────────────────────
def test_chunk_total_size_exceeded_returns_413_and_cleans(client: TestClient, tmp_path: Path):
    init = _init(client, size=10)
    assert init.status_code == 200, init.text
    upload_id = init.json()["upload_id"]
    resp = client.put(
        f"/api/uploads/{upload_id}/chunks/0",
        headers=_headers(),
        content=b"0123456789A",  # 11 bytes > 声明的 10
    )
    assert resp.status_code == 413, resp.text
    assert not (tmp_path / upload_id).exists()


def test_chunk_index_out_of_declared_range_rejected(client: TestClient):
    init = _init(client, size=10)
    upload_id = init.json()["upload_id"]
    resp = client.put(
        f"/api/uploads/{upload_id}/chunks/1",
        headers=_headers(),
        content=b"x",
    )
    assert resp.status_code == 400, resp.text


def test_chunk_oversized_rejected(client: TestClient):
    init = _init(client, size=10)
    upload_id = init.json()["upload_id"]
    resp = client.put(
        f"/api/uploads/{upload_id}/chunks/0",
        headers=_headers(),
        content=b"x" * (2 * 1024 * 1024 + 1),
    )
    assert resp.status_code == 413, resp.text


def test_complete_size_mismatch_cleans_directory(client: TestClient, tmp_path: Path):
    init = _init(client, size=5)
    upload_id = init.json()["upload_id"]
    resp = client.put(
        f"/api/uploads/{upload_id}/chunks/0",
        headers=_headers(),
        content=b"abc",  # 3 != 5
    )
    assert resp.status_code == 200, resp.text
    resp = client.post(f"/api/uploads/{upload_id}/complete", headers=_headers())
    assert resp.status_code == 400, resp.text
    assert not (tmp_path / upload_id).exists()


# ── M-8: session token 可通过 logout 吊销 ────────────────────────────────
def test_session_token_can_be_revoked(client: TestClient):
    ticket = issue_scoped_token("login", SECRET, 900)
    resp = client.post("/api/session", json={"ticket": ticket})
    assert resp.status_code == 200, resp.text
    token = resp.json()["token"]

    ok = _init(client)
    assert ok.status_code == 200
    # 带 session token 访问受保护接口
    resp = client.post(
        "/api/uploads/init",
        headers=_headers(token),
        json={"filename": "b.mp4", "size_bytes": 10, "content_type": "video/mp4"},
    )
    assert resp.status_code == 200, resp.text

    resp = client.post("/api/session/logout", headers=_headers(token))
    assert resp.status_code == 204

    resp = client.post(
        "/api/uploads/init",
        headers=_headers(token),
        json={"filename": "c.mp4", "size_bytes": 10, "content_type": "video/mp4"},
    )
    assert resp.status_code == 401, resp.text


def test_login_ticket_single_use(client: TestClient):
    ticket = issue_scoped_token("login", SECRET, 900)
    assert client.post("/api/session", json={"ticket": ticket}).status_code == 200
    assert client.post("/api/session", json={"ticket": ticket}).status_code == 401


# ── M-3: OBS 凭据不进入 obsutil argv ──────────────────────────────────────
def test_obs_credentials_not_in_argv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    import subprocess

    from app import obs

    obs_settings = Settings(obs_ak="test-ak", obs_sk="test-sk", obs_endpoint="obs.test")
    monkeypatch.setattr(obs, "settings", obs_settings)
    monkeypatch.setattr(obs, "_OBS_HOME", tmp_path)
    monkeypatch.setattr(obs, "_OBS_CONFIG", tmp_path / ".obsutilconfig")
    monkeypatch.setattr(obs, "_OBS_CRED_FILE", tmp_path / "no-such-creds")
    obs._obs_env.clear()
    obs._obs_cred_signature = None
    captured: dict = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["env"] = kwargs.get("env", {})
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(obs.subprocess, "run", fake_run)
    assert obs.refresh_obs_credentials(force=True) is True
    obs._obsutil("ls", timeout=1)
    # 3357ad0 起 obsutil 显式带 -config=<私有配置>，除此之外不允许任何额外参数
    cmd = captured["cmd"]
    assert cmd[0] == "obsutil", cmd
    assert "ls" in cmd[1:], cmd
    assert all(part == "ls" or part.startswith("-config=") for part in cmd[1:]), cmd
    assert all("-i=" not in part and "-k=" not in part for part in captured["cmd"])
    assert captured["env"].get("OBS_ACCESS_KEY_ID") == "test-ak"
    assert captured["env"].get("OBS_SECRET_ACCESS_KEY") == "test-sk"
    assert (tmp_path / ".obsutilconfig").exists()
    import os
    if os.name != "nt":
        # 仅在类 Unix 环境校验，Windows 上 chmod 语义不同。
        assert (tmp_path / ".obsutilconfig").stat().st_mode & 0o777 == 0o600


# ── 自动删除：同一对象重复调度只留最新、失败重试、重启可恢复 ──────────────
def test_delete_scheduling_dedupes_and_persists(monkeypatch, tmp_path: Path) -> None:
    """同一 key 重复签名不得让旧 deadline 提前删对象；重启后待删任务要能重建。

    2026-11-25 审计 H5：旧 schedule_delete 直接 heappush，同一对象被多次签名时
    堆里多条 deadline，最早那条到点就把仍被新链接引用的对象删了；且队列只在
    内存，服务重启后对象永远不删，违背"1 小时过期即删"的协议承诺。
    """
    import json

    from app import obs

    state_file = tmp_path / "pending-deletes.json"
    monkeypatch.setattr(obs, "_DELETE_STATE_FILE", state_file)
    monkeypatch.setattr(obs, "settings", Settings(
        obs_ak="ak", obs_sk="sk", auto_delete_after_expiry=True,
    ))
    # 阻止 worker 真起线程：这里只验证调度/持久化的数据结构。
    monkeypatch.setattr(obs, "_ensure_delete_worker", lambda: None)
    with obs._delete_lock:
        obs._delete_heap.clear()
        obs._delete_deadlines.clear()
        obs._delete_seq = 0

    try:
        obs.schedule_delete("done", "input/u/f.mp4", 100)
        first = obs._delete_deadlines[("done", "input/u/f.mp4")]
        obs.schedule_delete("done", "input/u/f.mp4", 300)
        second = obs._delete_deadlines[("done", "input/u/f.mp4")]
        assert second > first, "重复调度应更新为更晚的 deadline"
        assert len(obs._delete_heap) == 2, "旧任务留在堆里但出队时会被 seq 校验丢弃"
        assert len(obs._delete_deadlines) == 1

        data = json.loads(state_file.read_text(encoding="utf-8"))
        assert len(data) == 1 and data[0]["key"] == "input/u/f.mp4"

        # 模拟重启：清空内存，从文件重建。
        with obs._delete_lock:
            obs._delete_heap.clear()
            obs._delete_deadlines.clear()
        obs._load_delete_state()
        assert obs._delete_deadlines[("done", "input/u/f.mp4")] == second
    finally:
        with obs._delete_lock:
            obs._delete_heap.clear()
            obs._delete_deadlines.clear()


# ── OBS 大输出：下载走 DEVNULL，上传走临时文件（保留 403 自愈） ────────────
def test_obsutil_output_modes_avoid_pipe_and_keep_errors(monkeypatch, tmp_path: Path) -> None:
    """下载/上传都必须避开 obsutil 进度条撑爆管道，但上传要留住错误文本。

    2026-11-25 审计 H3：55db3f5 只给下载加了 quiet=True；上传侧仍是
    capture_output=True，同样的管道阻塞风险。但不能照抄 quiet —— 上传靠
    stderr 里的 403/ExpiredToken 关键字做凭证自愈，导 DEVNULL 会废掉自愈。
    方案：上传用 stderr_to_file，stderr 写临时文件（无管道缓冲限制）。
    """
    import subprocess

    from app import obs

    monkeypatch.setattr(obs, "_obs_env", {"OBS_ACCESS_KEY_ID": "ak", "OBS_SECRET_ACCESS_KEY": "sk"})
    calls: list[dict] = []

    def fake_run(cmd, **kwargs):
        calls.append(kwargs)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(obs.subprocess, "run", fake_run)

    # 下载：stdout/stderr 都导 DEVNULL，不产生管道。
    obs._obsutil("cp", "obs://b/k", str(tmp_path), quiet=True, timeout=1)
    assert calls[-1].get("stdout") == subprocess.DEVNULL
    assert calls[-1].get("stderr") == subprocess.DEVNULL
    assert "capture_output" not in calls[-1]

    # 上传：stdout 导 DEVNULL、stderr 写文件，且能读回错误文本供自愈识别。
    real_run = subprocess.run

    def run_with_stderr(cmd, **kwargs):
        err_file = kwargs.get("stderr")
        if hasattr(err_file, "write"):
            err_file.write(b"ERROR: ExpiredToken, please refresh\n")
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(obs.subprocess, "run", run_with_stderr)
    result = obs._obsutil("cp", str(tmp_path / "x"), "obs://b/k",
                          stderr_to_file=True, timeout=1)
    assert "ExpiredToken" in (result.stderr or "")

    # 默认模式仍走 capture_output（sign/rm/du/ls 需要文本回显）。
    monkeypatch.setattr(obs.subprocess, "run", fake_run)
    obs._obsutil("sign", "obs://b/k", timeout=1)
    assert calls[-1].get("capture_output") is True


# ── H-3: Caddy 配置必须删除认证头 ────────────────────────────────────────
def test_caddy_config_redacts_auth_headers():
    root = Path(__file__).resolve().parents[1]
    for name in ("Caddyfile", "deploy/Caddyfile.129"):
        text = (root / name).read_text(encoding="utf-8")
        assert "request>headers>X-Access-Token delete" in text, name
        assert "request>headers>Authorization delete" in text, name

# ── 审计 M3/M4：凭证过期统一自愈 + 配置写入/配额缓存并发安全 ──────────────
def test_obsutil_refreshes_credentials_on_expired_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """STS 过期时 sign/rm/du/ls 也必须强制刷新一次并重跑，不能一直 403。"""
    import subprocess

    from app import obs

    monkeypatch.setattr(obs, "_obs_env", {"OBS_ACCESS_KEY_ID": "ak"})
    calls: list[tuple[tuple[str, ...], dict]] = []

    def fake_once(*args, **kwargs):
        calls.append((args, kwargs))
        if len(calls) == 1:
            return subprocess.CompletedProcess(list(args), 403, "", "ERROR: ExpiredToken")
        return subprocess.CompletedProcess(list(args), 0, "https://signed.example/f", "")

    refreshed: list[bool] = []
    monkeypatch.setattr(obs, "_obsutil_once", fake_once)
    monkeypatch.setattr(
        obs, "refresh_obs_credentials", lambda force=False: refreshed.append(force) or True
    )
    obs._credential_retry_local.retrying = False

    result = obs._obsutil("sign", "obs://b/k", timeout=1)

    assert result.returncode == 0 and "https://signed.example/f" in result.stdout
    assert len(calls) == 2 and calls[0] == calls[1], "刷新后必须用同样参数重跑一次"
    assert refreshed == [True], "必须 force=True 刷新，否则签名未变还会 403"

    # 二次仍失败时不能无限递归：thread-local 标志只允许刷新一轮。
    obs._credential_retry_local.retrying = False
    calls.clear()
    refreshed.clear()
    def always_expired(*args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(list(args), 403, "", "ExpiredToken")

    monkeypatch.setattr(obs, "_obsutil_once", always_expired)
    failed = obs._obsutil("sign", "obs://b/k", timeout=1)
    assert failed.returncode == 403
    assert len(calls) == 2 and refreshed == [True], "只刷新一轮，不能无限重试"

    # 下载走 quiet，拿不到 stderr；cp -f 幂等，失败同样刷新重试一次。
    obs._credential_retry_local.retrying = False
    calls.clear()
    refreshed.clear()

    def fake_quiet(*args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(list(args), 1, None, None)

    monkeypatch.setattr(obs, "_obsutil_once", fake_quiet)
    obs._obsutil("cp", "obs://b/k", "/tmp/dst", quiet=True, timeout=1)
    assert len(calls) == 2 and refreshed == [True], "quiet 下载失败也要自愈重试一次"


def test_obs_config_refresh_is_serialized(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """并发刷新同一份凭据时，签名比对与写文件必须在同一临界区内。"""
    import threading
    import time

    from app import obs

    monkeypatch.setattr(obs, "settings", Settings(
        obs_ak="ak", obs_sk="sk", obs_endpoint="obs.test"
    ))
    monkeypatch.setattr(obs, "_OBS_HOME", tmp_path)
    monkeypatch.setattr(obs, "_OBS_CONFIG", tmp_path / ".obsutilconfig")
    monkeypatch.setattr(obs, "_OBS_CRED_FILE", tmp_path / "no-such-creds")
    monkeypatch.setattr(obs, "_obs_env", {})
    monkeypatch.setattr(obs, "_obs_cred_signature", None)

    writes: list[str] = []

    def counted_write(ak: str, sk: str, token: str) -> None:
        writes.append(ak)
        time.sleep(0.03)  # 放大临界区，旧代码会在这里被其他线程穿透

    monkeypatch.setattr(obs, "_write_obs_config", counted_write)

    barrier = threading.Barrier(5)
    outcomes: list[bool] = []

    def worker() -> None:
        barrier.wait()
        outcomes.append(obs.refresh_obs_credentials(force=False))

    threads = [threading.Thread(target=worker) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)

    assert all(outcomes) and len(outcomes) == 5
    assert writes == ["ak"], f"同一凭据并发刷新只应写一次，实际写了 {len(writes)} 次"


def test_bucket_usage_probe_is_single_flight(monkeypatch: pytest.MonkeyPatch) -> None:
    """配额缓存失效时，并发请求只能有一个线程真去跑 du/ls。"""
    import threading
    import time

    from app import obs

    cache: dict = {}
    monkeypatch.setattr(obs, "_usage_cache", cache)
    probes: list[str] = []

    def fake_probe(bucket: str) -> int:
        probes.append(bucket)
        time.sleep(0.03)
        return 123456

    monkeypatch.setattr(obs, "_probe_bucket_usage", fake_probe)

    barrier = threading.Barrier(6)
    results: list[int | None] = []

    def worker() -> None:
        barrier.wait()
        results.append(obs.bucket_usage_bytes("single-flight-test-bucket"))

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)

    assert probes == ["single-flight-test-bucket"], probes
    assert results == [123456] * 6


