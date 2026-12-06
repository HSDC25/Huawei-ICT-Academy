"""OBS 直传（多段上传）的接口回归测试。

直传模式下：init 签发多段预签名 URL；complete 走"合并 + HEAD 核验"，
**上传完成的权威时间点是服务端 HEAD 核验通过**，而不是前端自述。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import obs_sdk
from app.main import app


@pytest.fixture()
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture()
def sdk_stub(monkeypatch: pytest.MonkeyPatch):
    """把 OBS SDK 调用全部换成本地桩，不打真实 OBS。"""
    state = {"head_size": None, "complete_ok": True, "listed": None}
    monkeypatch.setattr(obs_sdk, "sdk_ready", lambda: True)
    monkeypatch.setattr(obs_sdk, "initiate_multipart", lambda key, **kw: "UID-TEST")
    monkeypatch.setattr(
        obs_sdk, "sign_upload_part_url",
        lambda key, uid, n, **kw: f"https://obs.example/put?partNumber={n}&uploadId={uid}",
    )
    monkeypatch.setattr(obs_sdk, "complete_multipart", lambda *a, **kw: state["complete_ok"])
    monkeypatch.setattr(
        obs_sdk, "head_object", lambda *a, **kw: {"size": state["head_size"], "etag": "e"}
    )
    # complete 前 list_parts 核验实际字节数、失败时 abort，都要桩掉，避免打真实 OBS。
    monkeypatch.setattr(obs_sdk, "list_parts", lambda *a, **kw: state["listed"])
    monkeypatch.setattr(obs_sdk, "abort_multipart", lambda *a, **kw: True)
    return state


def _init(client: TestClient, size: int = 16 * 1024 * 1024) -> dict:
    resp = client.post("/api/uploads/init", json={
        "filename": "video.mp4", "size_bytes": size, "content_type": "video/mp4",
    })
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_init_returns_direct_parts(client: TestClient, sdk_stub) -> None:
    data = _init(client)
    assert data["mode"] == "obs_direct", data
    assert data["chunk_size"] == 8 * 1024 * 1024, data
    # 16MB / 8MB = 2 段
    assert len(data["parts"]) == 2, data
    assert data["parts"][0]["partNumber"] == 1
    assert "uploadId=UID-TEST" in data["parts"][0]["url"]


def test_complete_direct_marks_ready_after_head_verify(client: TestClient, sdk_stub) -> None:
    size = 16 * 1024 * 1024
    data = _init(client, size)
    sdk_stub["head_size"] = size
    resp = client.post(f"/api/uploads/{data['upload_id']}/complete", json={
        "parts": [{"partNumber": 1, "etag": "e1"}, {"partNumber": 2, "etag": "e2"}],
        "media": {"duration_seconds": 12.0, "width": 1920, "height": 1080},
    })
    assert resp.status_code == 200, resp.text
    assert resp.json()["state"] == "ready", resp.json()
    # status 能拿到 ready 与 media
    st = client.get(f"/api/uploads/{data['upload_id']}/status")
    assert st.status_code == 200, st.text
    assert st.json()["state"] == "ready", st.json()


def test_complete_rejects_size_mismatch(client: TestClient, sdk_stub) -> None:
    """HEAD 核验大小不一致必须拒绝：这是防伪造/少传的关键防线。"""
    size = 16 * 1024 * 1024
    data = _init(client, size)
    sdk_stub["head_size"] = size - 1  # 云端比声明少 1 字节
    resp = client.post(f"/api/uploads/{data['upload_id']}/complete", json={
        "parts": [{"partNumber": 1, "etag": "e1"}, {"partNumber": 2, "etag": "e2"}],
    })
    assert resp.status_code == 409, resp.text


def test_complete_rejects_part_count_mismatch(client: TestClient, sdk_stub) -> None:
    size = 16 * 1024 * 1024
    data = _init(client, size)
    sdk_stub["head_size"] = size
    resp = client.post(f"/api/uploads/{data['upload_id']}/complete", json={
        "parts": [{"partNumber": 1, "etag": "e1"}],  # 少一段
    })
    assert resp.status_code == 400, resp.text


def test_complete_rejects_empty_parts(client: TestClient, sdk_stub) -> None:
    data = _init(client)
    resp = client.post(f"/api/uploads/{data['upload_id']}/complete", json={"parts": []})
    assert resp.status_code == 400, resp.text


def test_init_falls_back_when_sdk_not_ready(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """SDK/凭证不就绪时必须回退本地分片旧链路，不能影响本地与测试环境。"""
    monkeypatch.setattr(obs_sdk, "sdk_ready", lambda: False)
    data = _init(client)
    assert "mode" not in data or data.get("mode") != "obs_direct", data
    assert "parts" not in data, data
    assert data["chunk_size"] == 2 * 1024 * 1024, data


def test_complete_rejects_other_owner(client: TestClient, sdk_stub) -> None:
    """归属校验（审计中危项）：他人 upload_id 不能被当前主体 complete。"""
    size = 16 * 1024 * 1024
    resp = client.post(
        "/api/uploads/init",
        json={"filename": "video.mp4", "size_bytes": size, "content_type": "video/mp4"},
        headers={"X-Access-Token": "token-A"},
    )
    assert resp.status_code == 200, resp.text
    upload_id = resp.json()["upload_id"]
    sdk_stub["head_size"] = size
    # 另一个主体尝试 complete：归属不符 → 404（不暴露对象是否存在）
    resp2 = client.post(
        f"/api/uploads/{upload_id}/complete",
        json={"parts": [{"partNumber": 1, "etag": "e1"}, {"partNumber": 2, "etag": "e2"}]},
        headers={"X-Access-Token": "token-B"},
    )
    assert resp2.status_code == 404, resp2.text


def test_complete_rejects_when_head_size_missing(client: TestClient, sdk_stub) -> None:
    """HEAD 读不到大小时必须拒绝（审计中危项）：旧逻辑 actual is None 会跳过比较。"""
    data = _init(client)
    sdk_stub["head_size"] = None
    resp = client.post(f"/api/uploads/{data['upload_id']}/complete", json={
        "parts": [{"partNumber": 1, "etag": "e1"}, {"partNumber": 2, "etag": "e2"}],
    })
    assert resp.status_code == 409, resp.text


def test_complete_rejects_listed_size_mismatch(client: TestClient, sdk_stub) -> None:
    """complete 前 ListParts 核验：已上传分片总字节与声明不符必须 409（防少传/伪造）。"""
    size = 16 * 1024 * 1024
    data = _init(client, size)
    sdk_stub["head_size"] = size
    sdk_stub["listed"] = [{"partNumber": 1, "size": 1024}, {"partNumber": 2, "size": 1024}]
    resp = client.post(f"/api/uploads/{data['upload_id']}/complete", json={
        "parts": [{"partNumber": 1, "etag": "e1"}, {"partNumber": 2, "etag": "e2"}],
    })
    assert resp.status_code == 409, resp.text
