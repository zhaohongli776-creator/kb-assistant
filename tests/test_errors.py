"""统一错误体的形状测试（W2 的 12-05）。

这些用例守的不是"错了没有"——错误码本来就对；守的是**错的样子**：
客户端能不能只用一套判断读完所有失败。所以每条都断言 body 的两个键，
以及 error 这个稳定标识的字面值（它一改，前端就碎）。

    python -m pytest tests/test_errors.py -q
"""
from __future__ import annotations

import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import errors
import main
from repo import InMemoryRepo

VALID = {"filename": "policy.pdf", "size_bytes": 1024}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """内存仓库 + tmp 落盘目录，不碰数据库。"""
    monkeypatch.setenv("KB_UPLOAD_DIR", str(tmp_path / "uploads"))
    repo = InMemoryRepo()
    main.app.dependency_overrides[main.get_repo] = lambda: repo
    with TestClient(main.app) as c:
        c.repo = repo
        yield c
    main.app.dependency_overrides.clear()


def _assert_error(resp, status: int, code: str) -> dict:
    assert resp.status_code == status, resp.text
    body = resp.json()
    assert set(body) == {"error", "detail"}, body   # 形状固定：多一个少一个都算回归
    assert body["error"] == code
    assert body["detail"] not in (None, "", [], {})
    return body


def test_not_found_shape(env):
    body = _assert_error(env.get("/documents/999"), 404, "not_found")
    assert "999" in body["detail"]


def test_conflict_shape(env):
    assert env.post("/documents", json=VALID).status_code == 201
    _assert_error(env.post("/documents", json=VALID), 409, "conflict")


def test_bad_request_shape(env):
    _assert_error(env.get("/documents?limit=0"), 400, "invalid_limit")


def test_validation_error_keeps_detail_list(env):
    """Pydantic 的 422 只换外层：detail 仍是逐字段明细，前端能定位到哪个字段。"""
    body = _assert_error(env.post("/documents", json={"size_bytes": -1}), 422, "validation_error")
    assert isinstance(body["detail"], list)
    assert any("filename" in str(item.get("loc")) for item in body["detail"])


def test_extension_rejected_with_its_own_code(env):
    r = env.post("/documents/upload", files={"file": ("evil.exe", b"x", "application/octet-stream")})
    _assert_error(r, 422, "unsupported_extension")


def test_empty_file_has_its_own_code(env):
    r = env.post("/documents/upload", files={"file": ("empty.txt", b"", "text/plain")})
    _assert_error(r, 422, "empty_file")


def test_oversize_shape(env, monkeypatch):
    monkeypatch.setattr(main, "MAX_BYTES", 8)
    r = env.post("/documents/upload", files={"file": ("big.txt", b"x" * 64, "text/plain")})
    _assert_error(r, 413, "payload_too_large")


def test_unknown_path_uses_same_shape(env):
    """框架自己的 404 也走同一套形状，客户端不必区分"路由不存在"和"资源不存在"。"""
    _assert_error(env.get("/nope"), 404, "http_404")


def test_unhandled_exception_hides_internals(caplog):
    """兜底 500：一句人话 + 日志里留堆栈，响应里不留任何内部细节。"""
    small = FastAPI()
    errors.install(small)

    @small.get("/boom")
    def boom():
        raise RuntimeError("postgresql://user:secret@localhost/kb 炸了")

    client = TestClient(small, raise_server_exceptions=False)
    with caplog.at_level(logging.ERROR, logger="kb.errors"):
        r = client.get("/boom")

    _assert_error(r, 500, "internal_error")
    assert "secret" not in r.text and "postgresql" not in r.text
    assert "RuntimeError" in caplog.text      # 堆栈只在日志里
