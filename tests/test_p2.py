"""P2 加固回归：日志脱敏、错误回显、cv2 锁、许可与 CI 版本。"""
from __future__ import annotations

from pathlib import Path

from app.logging_utils import get_logger, public_error, sanitize
from app import invisible_wm

ROOT = Path(__file__).resolve().parent.parent


def test_sanitize_masks_signature_params() -> None:
    out = sanitize("GET /api/plans/x/plan?exp=1799999999&sig=deadbeefcafe HTTP/1.1")
    assert "deadbeefcafe" not in out
    assert "1799999999" not in out
    assert "sig=***" in out


def test_sanitize_masks_ticket_path() -> None:
    out = sanitize("/api/files/0123456789abcdef0123456789abcdef")
    assert "0123456789abcdef0123456789abcdef" not in out


def test_sanitize_escapes_newlines() -> None:
    out = sanitize("正常一行\n[OBS] 伪造的第二条日志\r\n第三行")
    assert "\n" not in out and "\r" not in out
    assert "伪造的第二条日志" in out, "内容保留但换行必须被转义"


def test_sanitize_masks_keys() -> None:
    out = sanitize("config sk = abcd1234efgh")
    assert "abcd1234efgh" not in out


def test_public_error_hides_exception_detail() -> None:
    exc = RuntimeError("/tmp/transcode_secret/obs://bucket/input/user-video.mp4")
    message = public_error(exc, where="转码")
    assert "user-video.mp4" not in message
    assert "错误码" in message


def test_logger_accepts_print_style_args() -> None:
    log = get_logger("test.p2")
    log.info("[Frames]", "count=", 3, "混合参数")
    log.warning("单行")
    log.error("err", ValueError("x"))


def test_cv2_patch_is_restored_and_locked() -> None:
    import cv2

    original = cv2.imread
    with invisible_wm._unicode_safe_cv2():
        assert cv2.imread is not original
    assert cv2.imread is original, "退出后必须还原全局函数"
    assert invisible_wm._CV2_PATCH_LOCK is not None


def test_licenses_page_lists_media_dependencies() -> None:
    html = (ROOT / "static" / "licenses.html").read_text(encoding="utf-8")
    for name in ("blind-watermark", "numpy", "opencv-python", "pywavelets"):
        assert name in html, f"许可页缺少 {name}"
    assert "0.165.0" in html, "fastapi 版本应与升级后一致"
    assert "LICENSE-3RD-PARTY" in html, "OpenCV 第三方许可说明不能省"


def test_ci_scanners_are_pinned() -> None:
    ci = (ROOT / "ci" / "teamcity_setup.ps1").read_text(encoding="utf-8")
    assert "ruff==0.14.4" in ci
    assert "pip-audit==2.10.1" in ci


def test_sanitize_filter_preserves_uvicorn_args_tuple() -> None:
    """uvicorn.access 的 5 元组不能被清空，否则 formatter 直接抛错。"""
    import logging

    from app.logging_utils import SanitizeFilter

    record = logging.LogRecord(
        name="uvicorn.access", level=logging.INFO, pathname="", lineno=0,
        msg='%s - "%s %s %s" %s',
        args=("127.0.0.1:1", "GET", "/api/plans/x/plan?exp=123&sig=secretvalue", "HTTP/1.1", 200),
        exc_info=None,
    )
    SanitizeFilter().filter(record)
    assert len(record.args) == 5, "参数个数必须保持，否则 uvicorn 格式化会崩"
    uri = record.args[2]
    assert "secretvalue" not in uri
    assert "sig=***" in uri


def test_obs_precheck_is_skipped_without_credentials() -> None:
    from app import obs

    original = (obs.settings.obs_ak, obs.settings.obs_sk)
    object.__setattr__(obs.settings, "obs_ak", "")
    object.__setattr__(obs.settings, "obs_sk", "")
    try:
        ok, _ = obs.check_obs_access(ttl=0)
        assert ok is True, "未配置 OBS 时不应在 init 就被预检拦下"
    finally:
        object.__setattr__(obs.settings, "obs_ak", original[0])
        object.__setattr__(obs.settings, "obs_sk", original[1])
