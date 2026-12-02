"""chunks 表的约束测试：外键级联、切片序号唯一、char_count 非负。

结构是 W2 定的，写入是 W3 的事——但没有这组测试，`on delete cascade`
和 `unique (document_id, chunk_index)` 就只是 DDL 里的两行注释，
改表时不会有人发现它们丢了。

和 test_pg_repo 一样：数据库不可达就整文件跳过。
"""
from __future__ import annotations

import uuid
from contextlib import closing

import pytest

import db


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
    not _pg_reachable(), reason="PostgreSQL 不可达（先跑 powershell -File .\\scripts\\pg.ps1 start）"
)


@pytest.fixture()
def conn():
    db.init_schema()
    c = db.connect()
    try:
        yield c
    finally:
        c.rollback()
        c.close()


@pytest.fixture()
def doc(conn):
    """一条临时文档，测试结束随事务回滚一起消失。"""
    fn = f"chunk-test-{uuid.uuid4().hex[:8]}.txt"
    with conn.cursor() as cur:
        cur.execute(
            "insert into documents (filename, size_bytes) values (%s, 10) returning id",
            (fn,),
        )
        doc_id = cur.fetchone()[0]
    yield doc_id


def _insert_chunk(conn, doc_id: int, idx: int, *, content: str = "x", chars: int = 1):
    with conn.cursor() as cur:
        cur.execute(
            "insert into chunks (document_id, chunk_index, content, char_count)"
            " values (%s, %s, %s, %s)",
            (doc_id, idx, content, chars),
        )


def test_chunk_roundtrip(conn, doc):
    _insert_chunk(conn, doc, 0, content="第一片", chars=3)
    with conn.cursor() as cur:
        cur.execute(
            "select chunk_index, content, char_count, created_at"
            " from chunks where document_id = %s",
            (doc,),
        )
        idx, content, chars, created = cur.fetchone()
    assert idx == 0
    assert content == "第一片"
    assert chars == 3
    assert created is not None


def test_duplicate_chunk_index_rejected(conn, doc):
    """同一文档同一序号插两次必须被拦住——W3 重复切片会撞在这里。"""
    _insert_chunk(conn, doc, 0)
    with pytest.raises(Exception) as exc:
        _insert_chunk(conn, doc, 0)
    assert "chunks_doc_order_uniq" in str(exc.value) or "unique" in str(exc.value).lower()


def test_delete_document_cascades_chunks(conn, doc):
    """删文档时切片必须跟着走，否则会留下查不到主人的孤儿切片。"""
    _insert_chunk(conn, doc, 0)
    _insert_chunk(conn, doc, 1)
    with conn.cursor() as cur:
        cur.execute("delete from documents where id = %s", (doc,))
        cur.execute("select count(*) from chunks where document_id = %s", (doc,))
        assert cur.fetchone()[0] == 0


def test_negative_char_count_rejected(conn, doc):
    with pytest.raises(Exception):
        _insert_chunk(conn, doc, 0, chars=-1)


def test_page_no_is_nullable(conn, doc):
    """docx/txt 没有页码，page_no 留空是合法状态，不能塞 0 冒充。"""
    _insert_chunk(conn, doc, 0)
    with conn.cursor() as cur:
        cur.execute(
            "select page_no from chunks where document_id = %s", (doc,)
        )
        assert cur.fetchone()[0] is None
