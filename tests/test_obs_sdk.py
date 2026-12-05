"""OBS 预签名封装的回归测试。

createSignedUrl 是纯本地 HMAC 计算（不发网络请求），所以下载/上传签名可以真实调用验证；
initiate/complete/head 才真正需要打 OBS，用假 client 覆盖。
"""
from __future__ import annotations

import pytest

from app import obs_sdk
from app.config import settings


@pytest.fixture()
def with_credentials(monkeypatch: pytest.MonkeyPatch):
    """给 settings 填一对假 AK/SK（仅用于本地签名计算，不访问网络）。"""
    object.__setattr__(settings, "obs_ak", "TESTAK")
    object.__setattr__(settings, "obs_sk", "TESTSK")
    object.__setattr__(settings, "obs_endpoint", "obs.cn-south-1.myhuaweicloud.com")
    object.__setattr__(settings, "obs_bucket_done", "done-bucket")
    object.__setattr__(settings, "obs_bucket_upload", "upload-bucket")
    yield
    object.__setattr__(settings, "obs_ak", "")
    object.__setattr__(settings, "obs_sk", "")


def test_not_ready_without_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """无凭证时必须降级，不能抛异常阻断本地/测试环境。"""
    monkeypatch.setattr(obs_sdk, "current_credentials", lambda: ("", "", ""))
    assert obs_sdk.sdk_ready() is False
    assert obs_sdk.sign_download_url("output/a/b.mp4", "b.mp4") == ""
    assert obs_sdk.sign_upload_part_url("input/a/b.mp4", "uid", 1) == ""
    assert obs_sdk.sign_put_url("input/a/b.mp4") == ""
    assert obs_sdk.initiate_multipart("input/a/b.mp4") == ""
    assert obs_sdk.complete_multipart("input/a/b.mp4", "uid", [{"partNumber": 1, "etag": "x"}]) is False
    assert obs_sdk.head_object("input/a/b.mp4") is None


def test_download_url_carries_attachment_and_signature(with_credentials) -> None:
    """下载直链必须带 response-content-disposition（否则跨域 <a download> 被忽略）。"""
    url = obs_sdk.sign_download_url("output/job1/成品.mp4", "成品.mp4")
    assert url.startswith("https://"), url
    assert "response-content-disposition=attachment" in url, url
    # 中文文件名按 RFC 5987 编码进 URL
    assert "filename" in url, url
    # 签名参数由 SDK 生成
    assert "Signature=" in url or "signature" in url.lower(), url
    assert "Expires=" in url or "expires" in url.lower(), url


def test_upload_part_url_has_partnumber_and_uploadid(with_credentials) -> None:
    url = obs_sdk.sign_upload_part_url("input/up1/video.mp4", "UPLOADID123", 3)
    assert "partNumber=3" in url, url
    assert "uploadId=UPLOADID123" in url, url
    assert url.startswith("https://"), url


def test_put_url_is_plain_put(with_credentials) -> None:
    url = obs_sdk.sign_put_url("input/up1/logo.png")
    assert url.startswith("https://"), url
    assert "logo.png" in url, url
    # 整传不带多段参数
    assert "partNumber" not in url, url


class _FakeBody:
    def __init__(self, upload_id: str) -> None:
        self.uploadId = upload_id


class _FakeResponse:
    def __init__(self, *, upload_id: str = "", status: int = 200, size: int = 0) -> None:
        self.body = _FakeBody(upload_id)
        self.status = status
        self.contentLength = size
        self.etag = "etag-1"


class _FakeClient:
    """记录调用参数的假 OBS client。"""
    calls: list[tuple] = []

    def initiateMultipartUpload(self, bucket, key, contentType=None):
        self.calls.append(("initiate", bucket, key, contentType))
        return _FakeResponse(upload_id="UID-1")

    def completeMultipartUpload(self, bucket, key, upload_id, request):
        self.calls.append(("complete", bucket, key, upload_id, request))
        return _FakeResponse(status=200)

    def getObjectMetadata(self, bucket, key):
        self.calls.append(("head", bucket, key))
        return _FakeResponse(size=2048)


def test_multipart_flow_uses_sdk(with_credentials, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeClient()
    fake.calls = []
    monkeypatch.setattr(obs_sdk, "_client", lambda: fake)

    upload_id = obs_sdk.initiate_multipart("input/up1/video.mp4", content_type="video/mp4")
    assert upload_id == "UID-1"

    ok = obs_sdk.complete_multipart(
        "input/up1/video.mp4", upload_id,
        [{"partNumber": 1, "etag": "e1"}, {"partNumber": 2, "etag": "e2"}],
    )
    assert ok is True

    head = obs_sdk.head_object("input/up1/video.mp4")
    assert head is not None and head["size"] == 2048, head

    kinds = [c[0] for c in fake.calls]
    assert kinds == ["initiate", "complete", "head"], kinds


def test_multipart_failure_returns_empty(with_credentials, monkeypatch: pytest.MonkeyPatch) -> None:
    class _Boom:
        def initiateMultipartUpload(self, *a, **k):
            raise RuntimeError("network down")

        def getObjectMetadata(self, *a, **k):
            raise RuntimeError("network down")

    monkeypatch.setattr(obs_sdk, "_client", lambda: _Boom())
    assert obs_sdk.initiate_multipart("input/up1/video.mp4") == ""
    assert obs_sdk.head_object("input/up1/video.mp4") is None
