"""chunks 聚合查询测试：document_stats / first_chunk_previews / chunk_size_histogram。

W2/D4 的判据是"这三个查询在真数据上答得对"，不是在类型上存在。所以每条用例
都自己造切片（含一个零切片文档），断言具体数字；结束把文档删掉，顺带验证级联。

真库不可达时整文件跳过——和 test_pg_repo / test_chunks 一样。
"""
from __future__ import annotations

import uuid
from contextlib import closing

import pytest

import db
from repo import PgRepo


def _pg_reachable() -> bool:
    try:
        with closing(db.connect(connect_timeout=2)) as conn:
            with conn.cursor() as cur:
                cur.execute("select 1")
                cur.fetchone()
        return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not _pg_reachable(), reason="PostgreSQL 不可达（先跑 scripts/pg.ps1 start）"
)


@pytest.fixture()
def repo():
    db.init_schema()
    return PgRepo()


@pytest.fixture()
def docs(repo):
    """两份文档：with_chunks 带 4 片，empty 一片没有。结束按 id 删除（级联清切片）。"""
    tag = uuid.uuid4().hex[:8]
    full = repo.create(f"query-full-{tag}.txt", 4000)
    empty = repo.create(f"query-empty-{tag}.txt", 10)
    with closing(db.connect()) as conn:
        with conn.cursor() as cur:
            for idx, chars in enumerate((199, 200, 700, 1500)):
                cur.execute(
                    "insert into chunks (document_id, chunk_index, content, char_count)"
                    " values (%s, %s, %s, %s)",
                    (full["id"], idx, "字" * chars, chars),
                )
        conn.commit()
    yield {"full": full, "empty": empty}
    repo.delete(full["id"])
    repo.delete(empty["id"])


def test_zero_chunk_document_still_listed(repo, docs):
    """还没切片的文档必须出现在 stats 里，否则"漏切"永远查不出来。"""
    rows = {r["id"]: r for r in repo.document_stats(200)}
    assert docs["empty"]["id"] in rows
    assert rows[docs["empty"]["id"]]["chunk_count"] == 0
    assert rows[docs["empty"]["id"]]["total_chars"] == 0


def test_stats_counts_and_char_total(repo, docs):
    rows = {r["id"]: r for r in repo.document_stats(200)}
    row = rows[docs["full"]["id"]]
    assert row["chunk_count"] == 4
    assert row["total_chars"] == 199 + 200 + 700 + 1500
    assert row["filename"] == docs["full"]["filename"]


def test_first_preview_is_chunk_zero_and_truncated(repo, docs):
    previews = {p["document_id"]: p for p in repo.first_chunk_previews(200)}
    p = previews[docs["full"]["id"]]
    assert p["chunk_index"] == 0
    assert p["char_count"] == 199
    assert len(p["preview"]) == 80          # left(content, 80) 真的截断
    assert docs["empty"]["id"] not in previews   # 零切片文档没有预览，不是空字符串


def test_histogram_bucket_boundaries(repo, docs):
    """199 落在 '<200'，200 落在 '200-500'——分档边界写错一位，统计就整体漂移。"""
    buckets = {b["bucket"]: b for b in repo.chunk_size_histogram(docs["full"]["id"])}
    assert buckets["<200"]["chunks"] == 1
    assert buckets["200-500"]["chunks"] == 1
    assert buckets["500-1000"]["chunks"] == 1
    assert buckets[">1000"]["chunks"] == 1


def test_http_delete_removes_chunks(repo, docs):
    """删文档走 HTTP 接口，切片必须跟着没——级联写在 DDL 里，验在接口上。"""
    from fastapi.testclient import TestClient

    import main

    main.app.dependency_overrides[main.get_repo] = lambda: repo
    try:
        client = TestClient(main.app)
        target = docs["full"]["id"]
        assert client.delete(f"/documents/{target}").status_code == 204
    finally:
        main.app.dependency_overrides.clear()

    with closing(db.connect()) as conn:
        with conn.cursor() as cur:
            cur.execute("select count(*) from chunks where document_id = %s", (target,))
            assert cur.fetchone()[0] == 0
    assert target not in {r["id"] for r in repo.document_stats(200)}


def test_replace_chunks_writes_status_and_overwrites_previous(repo):
    """重切一次不能撞 unique(document_id, chunk_index)：先删后插。"""
    doc = repo.create(f"replace-{uuid.uuid4().hex[:8]}.txt", 100)
    try:
        first = [
            {"chunk_index": 0, "content": "甲" * 10, "char_count": 10, "page_no": 1},
            {"chunk_index": 1, "content": "乙" * 20, "char_count": 20, "page_no": None},
        ]
        repo.replace_chunks(doc["id"], "chunked", first)
        assert repo.chunks_of(doc["id"]) == first
        assert repo.get(doc["id"])["status"] == "chunked"

        # 再切一遍：旧切片清空，不报唯一约束冲突
        repo.replace_chunks(doc["id"], "no_text", [])
        assert repo.chunks_of(doc["id"]) == []
        assert repo.get(doc["id"])["status"] == "no_text"
    finally:
        repo.delete(doc["id"])
