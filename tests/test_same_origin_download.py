"""下载链接取舍：带 attachment 的 OBS 直链优先，同源票据兜底。

OBS 签名 URL 跨域，浏览器只对同源链接兑现 `<a download>`；跨域链接上 download
属性被忽略，点击变成当前页跳转 —— 于是页面的 beforeunload 守卫弹出"是否离开该
网站"，用户点取消什么也没下到，点确定则丢掉页面状态。早期因此改成同源票据。

2026-12-05 的直链改造补上了这个前提：sign_download_url 把
response-content-disposition=attachment 放进签名参数，浏览器收到就强制落盘，跨域
也能下。但前端下载按钮一直没切过去，票据优先 —— /api/files/{token} 会先用 obsutil
把整个对象从 OBS 拉到服务器磁盘再转发，两跳、两次完整传输，下载慢一倍（2026-12-13
用户实测发现下载链接是 /api/files/ 而不是 OBS 直链）。

这里钉住：直链带 attachment 时必须选直链；票据仍要在直链缺失时兜底且真的能把
文件流出来。
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.config import settings


def _ffmpeg() -> str:
    configured = str(getattr(settings, "ffmpeg_path", "") or "")
    if configured and Path(configured).exists():
        return configured
    found = shutil.which("ffmpeg")
    if not found:
        pytest.skip("本机没有可用的 ffmpeg")
    return found


def _make_png(path: Path, color: str = "0x1A73E8") -> Path:
    subprocess.run(
        [_ffmpeg(), "-y", "-v", "error", "-f", "lavfi", "-i",
         f"color=c={color}:s=160x90:d=1", "-frames:v", "1", str(path)],
        check=True,
    )
    return path


@pytest.fixture()
def gif_result(monkeypatch, tmp_path: Path) -> dict:
    """跑一次 GIF 合成，拿到带 file_url 的响应。"""
    src_png = _make_png(tmp_path / "a.png")
    seq = iter([src_png, src_png])

    def fake_download(key, local_dir, bucket=None):
        d = Path(local_dir)
        d.mkdir(parents=True, exist_ok=True)
        if key.endswith("animation.gif"):
            out = d / "animation.gif"
            out.write_bytes(b"GIF89a-ticket-test")
            return out
        dst = d / f"src_{len(list(d.iterdir()))}.png"
        shutil.copy(next(seq, src_png), dst)
        return dst

    monkeypatch.setattr(main, "download_from_obs", fake_download)
    monkeypatch.setattr(main, "upload_to_obs", lambda *a, **k: True)
    monkeypatch.setattr(main, "sign_url_autodelete", lambda *a, **k: "https://fake-obs/out")

    client = TestClient(main.app)
    resp = client.post(
        "/api/media/gif",
        json={"upload_ids": ["a" * 16, "b" * 16], "filenames": ["a.png", "b.png"],
              "fps": 2, "loop": 0, "max_length": 160},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_gif_result_carries_same_origin_url(gif_result: dict) -> None:
    file_url = gif_result.get("file_url") or ""
    assert file_url.startswith("/api/files/"), file_url
    # 跨域签名链接仍然保留，给 <img> 预览用（图片不受同源限制）
    assert gif_result.get("download_url", "").startswith("https://fake-obs/")


def test_ticket_url_streams_file_as_attachment(gif_result: dict) -> None:
    client = TestClient(main.app)
    resp = client.get(gif_result["file_url"])
    assert resp.status_code == 200, resp.text
    assert resp.content == b"GIF89a-ticket-test"
    disposition = resp.headers.get("content-disposition", "")
    assert "attachment" in disposition and "animation.gif" in disposition


def test_unknown_ticket_is_rejected() -> None:
    client = TestClient(main.app)
    resp = client.get("/api/files/deadbeefdeadbeef")
    assert resp.status_code in (403, 404), resp.text


def test_ticket_can_be_downloaded_more_than_once(gif_result: dict) -> None:
    """同一票据要能反复下载：用户点两次、浏览器重试、断点续传都不该失效。

    旧实现的坑在别处：每次轮询都新签一批票据，把 500 条上限的存储冲掉，
    用户真去点时那条链接已经不在了。
    """
    client = TestClient(main.app)
    for _ in range(2):
        resp = client.get(gif_result["file_url"])
        assert resp.status_code == 200, resp.text
        assert resp.content == b"GIF89a-ticket-test"


def test_ticket_url_is_stable_across_polls() -> None:
    """同一产物的 file_url 必须稳定，否则每 1.5 秒轮询都在制造新票据。"""
    first = main._ticket_url("output/fp/up/x.png", "x.png")
    second = main._ticket_url("output/fp/up/x.png", "x.png")
    assert first == second, (first, second)
    # 不同产物仍要拿到不同票据
    assert main._ticket_url("output/fp/up/y.png", "y.png") != first


def test_range_probe_supported(gif_result: dict) -> None:
    """前端先探 1 字节来提前发现失效链接，服务端得支持 Range。"""
    client = TestClient(main.app)
    resp = client.get(gif_result["file_url"], headers={"Range": "bytes=0-0"})
    assert resp.status_code in (200, 206), resp.text
    assert resp.content[:1] == b"G"


def test_ticket_disabled_without_secret_and_flag_off(gif_result: dict) -> None:
    """没配 DOWNLOAD_SECRET 且 ALLOW_INSECURE_DOWNLOADS=0 时必须明确拒绝。

    旧实现是无条件放行（只打一行 print），运维按 .env.example 的默认值 0 以为
    "不安全下载已关闭"，实际仍在放行 —— 开关名不副实（审计 SEC-04）。
    现在返回 503 而不是 403：链接本身没被伪造，是服务端没配好，运维要能一眼分清。
    """
    object.__setattr__(settings, "download_secret", "")
    object.__setattr__(settings, "allow_insecure_downloads", False)
    try:
        client = TestClient(main.app)
        resp = client.get(gif_result["file_url"])
        assert resp.status_code == 503, resp.text
        assert "DOWNLOAD_SECRET" in resp.json()["detail"]
    finally:
        object.__setattr__(settings, "download_secret", "")
        object.__setattr__(settings, "allow_insecure_downloads", True)


def test_ticket_works_without_secret_when_insecure_allowed(gif_result: dict) -> None:
    """显式打开 ALLOW_INSECURE_DOWNLOADS=1 时才放行无签名下载。

    本地演示最容易漏配这一项，一旦漏了前端只能看到浏览器那句"无法下载 -
    出现问题"，完全查不出原因；所以保留这条逃生通道，但必须显式开启。
    """
    object.__setattr__(settings, "download_secret", "")
    object.__setattr__(settings, "allow_insecure_downloads", True)
    try:
        client = TestClient(main.app)
        resp = client.get(gif_result["file_url"])
        assert resp.status_code == 200, resp.text
        assert resp.content == b"GIF89a-ticket-test"
    finally:
        object.__setattr__(settings, "download_secret", "")
        object.__setattr__(settings, "allow_insecure_downloads", True)


def test_download_is_rate_limited_per_client(gif_result: dict) -> None:
    """票据下载要独立限流（审计 SEC-02）。

    /api/files/{token} 是 GET，不走中间件里只管 POST/PUT 的那套；而每命中一次
    就要从 OBS 完整拉一遍对象，票据又能在一小时内反复用 —— 不限就等于给了
    一条放大带宽/磁盘 IO 的通道。
    """
    key = "downloads:testclient"
    main.planner_limiter.reset(key)
    object.__setattr__(settings, "rate_limit_downloads_per_minute", 2)
    try:
        client = TestClient(main.app)
        assert client.get(gif_result["file_url"]).status_code == 200
        assert client.get(gif_result["file_url"]).status_code == 200
        resp = client.get(gif_result["file_url"])
        assert resp.status_code == 429, resp.text
        # 限流要告诉前端等多久，别让它立刻重试又撞墙
        assert int(resp.headers["Retry-After"]) >= 1
    finally:
        object.__setattr__(settings, "rate_limit_downloads_per_minute", 9999)
        main.planner_limiter.reset(key)


def test_ticket_requires_signature_when_secret_is_set(gif_result: dict) -> None:
    """配了密钥就必须验签：裸链接 403，带有效签名的链接 200。

    票据是在无密钥状态下签发的，这里拿同一个 path 现签一次，避免改动全局配置去
    影响其它写接口的鉴权（配了 download_secret 后写接口本来就要求会话令牌）。
    """
    bare = str(gif_result["file_url"]).split("?")[0]
    object.__setattr__(settings, "download_secret", "test-secret-for-this-test")
    object.__setattr__(settings, "allow_insecure_downloads", False)
    try:
        signed = main._download_url(bare)
        assert "sig=" in signed, signed
        client = TestClient(main.app)
        assert client.get(bare).status_code == 403
        assert client.get(signed).status_code == 200
    finally:
        object.__setattr__(settings, "download_secret", "")
        object.__setattr__(settings, "allow_insecure_downloads", True)


def test_ticket_url_lives_as_long_as_the_one_hour_promise() -> None:
    """同源票据必须和页面/协议承诺的「1 小时有效」一致，且不超过对象存活时间。

    2026-11-24 线上问题：对象与票据本体都活 1 小时，唯独**用户实际点击**的同源
    票据链接只签了 600s（10 分钟）。用户过一会儿再点就 403「下载链接已失效」，
    观感就是"下载的东西还没到 1 小时就被删了"。这里同时钉住两条：
      1. 默认签名寿命 ≥ 3500s（即兑现 1 小时承诺，允许少量时钟/测试误差）；
      2. 永不超过 store_ttl / signed_url_ttl 的最小值（否则链接比对象活得久，
         点开就是 404「产物不存在或已过期」）。
    """
    def _expire_delta() -> int:
        signed = main._download_url("/api/files/ttl-probe")
        query = signed.split("?", 1)[1] if "?" in signed else ""
        exp = next(
            (int(v) for k, v in (p.split("=", 1) for p in query.split("&")) if k == "exp"),
            0,
        )
        return exp - int(__import__("time").time())

    original = {
        name: getattr(settings, name)
        for name in ("download_secret", "download_ttl_seconds",
                     "store_ttl_seconds", "signed_url_ttl_seconds")
    }
    try:
        object.__setattr__(settings, "download_secret", "ttl-test-secret")
        object.__setattr__(settings, "download_ttl_seconds", 3600)
        object.__setattr__(settings, "store_ttl_seconds", 3600)
        object.__setattr__(settings, "signed_url_ttl_seconds", 3600)
        assert _expire_delta() >= 3500, "同源链接必须约 1 小时有效，不能只有 10 分钟"

        # 任一 TTL 被调小时，链接必须跟着缩短，绝不能比对象/票据活得更久。
        object.__setattr__(settings, "signed_url_ttl_seconds", 120)
        assert _expire_delta() <= 120, "链接比 OBS 对象活得久，过期后会点出 404"
        object.__setattr__(settings, "signed_url_ttl_seconds", 3600)
        object.__setattr__(settings, "store_ttl_seconds", 90)
        assert _expire_delta() <= 90, "链接比内存票据活得久，过期后会点出 404"
    finally:
        for name, value in original.items():
            object.__setattr__(settings, name, value)


def _run_download_href_module(script_body: str) -> dict:
    """真的把判定模块跑起来取值，而不是读源码字符串。

    判定逻辑抽在无 DOM 依赖的 download-href.js 里，可以脱离浏览器单测；只断言源码
    字符串的话，把优先级写反（票据优先）测试照样绿，而那正是下载慢一倍的根因。
    """
    node = shutil.which("node")
    if not node:
        pytest.skip("node 不可用，跳过前端模块行为测试")
    module_uri = (
        Path(__file__).resolve().parent.parent / "static" / "js" / "download-href.js"
    ).as_uri()
    script = f"const m = await import({json.dumps(module_uri)});\n{script_body}\n"
    result = subprocess.run(
        [node, "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, f"node 执行失败：{result.stderr}"
    return json.loads(result.stdout)


def test_pick_download_href_prefers_attachment_direct_url() -> None:
    """带 attachment 的直链必须胜出：走它才省掉服务器那一跳。"""
    direct = "https://obs.example/output/a.mp4?response-content-disposition=attachment&sig=x"
    ticket = "/api/files/abc?exp=1&sig=y"
    out = _run_download_href_module(
        "console.log(JSON.stringify({"
        f"both: m.pickDownloadHref({json.dumps(direct)}, {json.dumps(ticket)}),"
        f"directOnly: m.pickDownloadHref({json.dumps(direct)}, \"\"),"
        "}));"
    )
    assert out["both"]["href"] == direct, "有带 attachment 的直链时必须选直链"
    assert out["both"]["needsNewTab"] is False, "带 attachment 的直链不会跳页，不该开新标签"
    assert out["directOnly"]["href"] == direct


def test_pick_download_href_falls_back_to_ticket() -> None:
    """直链缺失或签名没带 attachment 时必须回落票据，否则按钮会凭空消失。"""
    ticket = "/api/files/abc?exp=1&sig=y"
    plain = "https://obs.example/output/a.mp4?sig=x"
    out = _run_download_href_module(
        "console.log(JSON.stringify({"
        f"empty: m.pickDownloadHref(\"\", {json.dumps(ticket)}),"
        f"missing: m.pickDownloadHref(undefined, {json.dumps(ticket)}),"
        f"noAttachment: m.pickDownloadHref({json.dumps(plain)}, {json.dumps(ticket)}),"
        "}));"
    )
    for case in ("empty", "missing", "noAttachment"):
        assert out[case]["href"] == ticket, f"{case}: 应回落同源票据"
        assert out[case]["needsNewTab"] is False, f"{case}: 票据是同源地址，不该开新标签"


def test_pick_download_href_marks_cross_origin_without_attachment() -> None:
    """只剩无 attachment 的跨域链接时必须开新标签，否则点击会把当前页带走。"""
    plain = "https://obs.example/output/a.mp4?sig=x"
    out = _run_download_href_module(
        "console.log(JSON.stringify({"
        f"plain: m.pickDownloadHref({json.dumps(plain)}, \"\"),"
        "none: m.pickDownloadHref(\"\", \"\"),"
        "}));"
    )
    assert out["plain"]["href"] == plain
    assert out["plain"]["needsNewTab"] is True, "跨域且无 attachment：不拦截就会跳页"
    assert out["none"] == {"href": "", "needsNewTab": False}


def test_frontend_wires_pick_download_href_everywhere() -> None:
    """四处下载入口都必须走同一个取舍函数，不能有一处还留着票据优先。"""
    root = Path(__file__).resolve().parent.parent
    main_js = (root / "static" / "js" / "main.js").read_text(encoding="utf-8")
    transcode_js = (root / "static" / "js" / "transcode.js").read_text(encoding="utf-8")
    download_js = (root / "static" / "js" / "download.js").read_text(encoding="utf-8")

    # GIF 下载卡（main.js）
    assert "pickDownloadHref(result.download_url, result.file_url)" in main_js
    # 主产物、逐帧 ZIP、其余产物（transcode.js）
    assert "pickDownloadHref(downloadUrl, result.file_url)" in transcode_js
    assert "pickDownloadHref(result.frames_zip_url, result.frames_zip_file_url)" in transcode_js
    assert "pickDownloadHref(a && a.download_url, a && a.file_url)" in transcode_js
    # 全局点击拦截器用同一个 attachment 判定
    assert "isAttachmentDirectUrl(href)" in download_js
    # 旧写法必须清干净：留着就说明还有入口没切过去
    for legacy in ("result.file_url || result.download_url",
                   "result.file_url || downloadUrl",
                   "result.frames_zip_file_url || result.frames_zip_url",
                   "a.file_url || a.download_url"):
        assert legacy not in main_js + transcode_js, f"仍有入口保留票据优先：{legacy}"


def test_frontend_takes_over_ticket_downloads() -> None:
    """前端要拦下票据链接的点击，把服务端 detail 说给用户，而不是交给浏览器。"""
    root = Path(__file__).resolve().parent.parent
    main_js = (root / "static" / "js" / "main.js").read_text(encoding="utf-8")
    download_js = (root / "static" / "js" / "download.js").read_text(encoding="utf-8")
    assert "installTicketDownloads" in main_js
    assert "/api/files/" in download_js
    # 先探 1 字节，失败时 toast 服务端 detail
    assert "bytes=0-0" in download_js
    assert "toast(" in download_js


def test_image_mode_hides_player_controls() -> None:
    """图片产物不该残留视频进度条。

    `.lc-controls` 自己写了 display:flex，会盖掉浏览器对 [hidden] 的默认样式，
    所以两条规则都得在：一条按 .is-image，一条兜住 hidden 属性。
    """
    root = Path(__file__).resolve().parent.parent
    css = (root / "static" / "styles.css").read_text(encoding="utf-8")
    assert ".result-video-wrap.is-image > .lc-controls" in css
    assert ".lc-controls[hidden]" in css


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("output/abc123/pic.png", "done"),
        ("done/abcdef/animation.gif", "done"),
        ("done/abcdef/clip.mp4", "done"),
        ("input/abcdef/src.mp4", "upload"),
    ],
)
def test_ticket_bucket_matches_product_namespace(key: str, expected: str) -> None:
    """同源票据必须按产物所在的桶找对象，否则点下载就是 404。

    2026-11-25 审计 H1：_bucket_for_key 只认 ``output/``；但图片缩放、GIF 合成、
    GIF 帧 ZIP、视频裁剪、精彩片段这 5 个同步端点都把产物存进 ``done/`` 前缀
    （实际落在成品桶），票据却判成上传桶 → 用户点 file_url 拿不到对象。
    """
    bucket = main._bucket_for_key(key)
    want = settings.obs_bucket_done if expected == "done" else settings.obs_bucket_upload
    assert bucket == want, f"{key} 应落在 {want}，实际 {bucket}"


def test_ticket_index_and_store_evict_together(monkeypatch) -> None:
    """两套 LRU 必须同步淘汰：不能让索引指向已被存储侧清掉的死票据。

    2026-11-25 审计 M1：download_tickets 与 _ticket_index 各自按 max_stored_items
    淘汰，命中时又都没 move_to_end。高并发下索引可能留着已淘汰的 token，
    页面拿到链接点下去就是 403。
    """
    from dataclasses import replace

    main.download_tickets.clear()
    main._ticket_index.clear()
    monkeypatch.setattr(main, "settings", replace(main.settings, max_stored_items=2))
    try:
        urls = [main._ticket_url(f"done/u/{i}.png", f"{i}.png") for i in range(4)]
        tokens = [u.split("/api/files/")[1].split("?")[0] for u in urls]
        assert len(main._ticket_index) == 2
        assert set(main.download_tickets) == {tokens[-1], tokens[-2]}

        # 命中旧产物也要刷新 LRU 位置，不能让它立刻被下一次签发挤掉
        main._ticket_url("done/u/2.png", "2.png")
        assert list(main._ticket_index)[-1][0] == "done/u/2.png"
        assert tokens[-2] in main.download_tickets
    finally:
        main.download_tickets.clear()
        main._ticket_index.clear()
