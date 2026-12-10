"""上传链接上解析与切片之后的行为：状态流转、失败回滚、扩展名收口。

和 test_upload 分开：那个文件守的是"落盘与清理"，这个文件守的是
"文件内容真的变成了切片"。两者都用内存仓库，不需要数据库。
"""
from __future__ import annotations

import io

import docx
import openpyxl
import pytest
from fastapi.testclient import TestClient

import main
from chunk import MAX_CHARS
from repo import InMemoryRepo


@pytest.fixture()
def env(tmp_path, monkeypatch):
    root = tmp_path / "uploads"
    monkeypatch.setenv("KB_UPLOAD_DIR", str(root))
    repo = InMemoryRepo()
    main.app.dependency_overrides[main.get_repo] = lambda: repo
    with TestClient(main.app) as c:
        c.repo = repo
        c.upload_root = root
        yield c
    main.app.dependency_overrides.clear()


def files_in(root):
    return sorted(p.name for p in root.glob("*"))


def _docx_bytes(paragraphs: list[str]) -> bytes:
    document = docx.Document()
    for text in paragraphs:
        document.add_paragraph(text)
    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


def _xlsx_bytes(rows: list[list]) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "参数"
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_docx_upload_is_parsed_and_sliced(env):
    paragraphs = [f"第{i}段" + "字" * 300 for i in range(6)]
    r = env.post(
        "/documents/upload",
        files={
            "file": (
                "notes.docx",
                _docx_bytes(paragraphs),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert r.status_code == 201
    body = r.json()
    assert body["status"] == "chunked"

    chunks = env.repo.chunks_of(body["id"])
    assert len(chunks) >= 2
    assert [c["chunk_index"] for c in chunks] == list(range(len(chunks)))
    assert all(c["char_count"] == len(c["content"]) for c in chunks)
    assert all(c["char_count"] <= MAX_CHARS for c in chunks)
    assert all(c["page_no"] is None for c in chunks)

    joined = "\n".join(c["content"] for c in chunks)
    for i in range(6):
        assert f"第{i}段" in joined, "段落内容丢了"


def test_xlsx_upload_repeats_sheet_header_in_every_chunk(env):
    rows = [["材料", "数量"]] + [[f"规格{i}", i] for i in range(120)]
    r = env.post(
        "/documents/upload",
        files={
            "file": (
                "params.xlsx",
                _xlsx_bytes(rows),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert r.status_code == 201
    body = r.json()
    assert body["status"] == "chunked"

    chunks = env.repo.chunks_of(body["id"])
    assert len(chunks) >= 2
    assert all(c["content"].startswith("[sheet: 参数]\n材料 | 数量\n") for c in chunks)


def test_upload_without_text_is_no_text_not_an_error(env):
    """扫描件、纯图 docx：空文本是这类文件的性质，不是故障。"""
    r = env.post(
        "/documents/upload",
        files={
            "file": (
                "blank.docx",
                _docx_bytes([]),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert r.status_code == 201
    body = r.json()
    assert body["status"] == "no_text"
    assert env.repo.chunks_of(body["id"]) == []


def test_unparsable_file_rolls_back_row_and_file(env):
    """文件名 .pdf、内容不是 PDF：422 的同时，库行与磁盘文件都不能留下。"""
    r = env.post(
        "/documents/upload", files={"file": ("broken.pdf", b"this is not a pdf", "application/pdf")}
    )
    assert r.status_code == 422
    assert r.json()["error"] == "parse_failed"
    assert env.repo.list() == []
    assert files_in(env.upload_root) == []


def test_text_upload_is_sliced(env):
    content = "\n\n".join(["第一段" + "字" * 300, "第二段" + "字" * 300])
    r = env.post(
        "/documents/upload",
        files={"file": ("notes.md", content.encode("utf-8"), "text/markdown")},
    )
    assert r.status_code == 201
    body = r.json()
    assert body["status"] == "chunked"
    assert env.repo.chunks_of(body["id"])[0]["content"].startswith("第一段")


def test_legacy_xls_is_rejected_by_name(env):
    """老 .xls 不在白名单：直接在拿文件时挡掉，别等解析层报错。"""
    r = env.post("/documents/upload", files={"file": ("old.xls", b"\xd0\xcf\x11\xe0", "application/vnd.ms-excel")})
    assert r.status_code == 422
    assert r.json()["error"] == "unsupported_extension"
    assert files_in(env.upload_root) == []


def test_delete_drops_chunks(env):
    r = env.post(
        "/documents/upload",
        files={"file": ("drop.md", ("有" * 200).encode("utf-8"), "text/markdown")},
    )
    body = r.json()
    assert env.repo.chunks_of(body["id"])
    assert env.delete(f"/documents/{body['id']}").status_code == 204
    assert env.repo.chunks_of(body["id"]) == []


def test_uploaded_status_is_visible_from_get(env):
    body = env.post(
        "/documents/upload",
        files={"file": ("shown.txt", ("内容" * 100).encode("utf-8"), "text/plain")},
    ).json()
    assert env.get(f"/documents/{body['id']}").json()["status"] == "chunked"
