"""sql/reports.sql 三条查询的行为测试（W2 的 12-03）。

测的是**文件里的 SQL 本身**（经 reports.load() 装载），不是 SQL 的复印件。
换掉一条查询的实现、写错 having 的条件、CASE 分支掉了——这里就红。

和 test_pg_repo / test_chunks 一样：数据库不可达就整文件跳过；数据全在事务里，
结束回滚，真库不留痕。断言一律按文件名前缀圈定自己的行，不受库里既有数据影响。
"""
from __future__ import annotations

import uuid
from contextlib import closing
from datetime import datetime, timezone

import pytest

import db
import reports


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
def tag():
    return f"rtest-{uuid.uuid4().hex[:8]}"


def _add_doc(conn, filename: str, *, size: int = 100, status: str = "pending", uploaded_at=None) -> int:
    with conn.cursor() as cur:
        if uploaded_at is None:
            cur.execute(
                "insert into documents (filename, size_bytes, status) values (%s, %s, %s) returning id",
                (filename, size, status),
            )
        else:
            cur.execute(
                "insert into documents (filename, size_bytes, status, uploaded_at)"
                " values (%s, %s, %s, %s) returning id",
                (filename, size, status, uploaded_at),
            )
        return cur.fetchone()[0]


def _add_chunk(conn, doc_id: int, idx: int = 0) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "insert into chunks (document_id, chunk_index, content, char_count)"
            " values (%s, %s, 'x', 1)",
            (doc_id, idx),
        )


def test_unsliced_documents_ignores_sliced_ones(conn, tag):
    """left join + having count(c.id) = 0：有切片的文档必须从缺口清单里消失。

    这是 count(*) 与 count(c.id) 的分水岭——写成 count(*) 的话，
    左连接后没切片的文档也有 1 行，条件永远不成立，Q1 恒为空。
    """
    sliced = _add_doc(conn, f"{tag}-sliced.pdf")
    _add_chunk(conn, sliced, 0)
    _add_chunk(conn, sliced, 1)
    unsliced = _add_doc(conn, f"{tag}-unsliced.pdf")

    _, rows = reports.run(conn, "unsliced_documents")
    ids = {r[0] for r in rows}
    assert unsliced in ids
    assert sliced not in ids


def test_by_extension_handles_missing_and_trailing_dot(conn, tag):
    """扩展名要小写、要合并同类；没有点号的文件名不能变成"扩展名=文件名"。"""
    _add_doc(conn, f"{tag}-a.ZZQ", size=1_000)
    _add_doc(conn, f"{tag}-b.zzq", size=3_000)
    _add_doc(conn, f"{tag}-noext", size=500)  # 点号都没有

    _, rows = reports.run(conn, "by_extension")
    by_ext = {str(r[0]): r for r in rows}

    assert "zzq" in by_ext, "大小写没归一：ZZQ 应该并进 zzq"
    assert by_ext["zzq"][1] == 2
    # 1000 + 3000 = 4000 字节；pg_size_pretty 以 1024 为进位，不到 4096 就按字节显示
    assert by_ext["zzq"][2] == "4000 bytes", f"两条加起来应该是 4000 字节，实际 {by_ext['zzq'][2]}"
    assert "(无扩展名)" in by_ext
    # 关键断言：如果 split_part 的 -1 直接当了扩展名，这里会出现一条以 tag 开头的分组
    assert not [e for e in by_ext if e.startswith(tag)], "无点号的文件名被当成了扩展名"


def test_daily_uploads_counts_by_day_and_runs_total(conn, tag):
    """按天聚合 + 窗口累计：运行合计等于当天及之前所有天的和。"""
    d1 = datetime(1999, 3, 1, 12, 0, tzinfo=timezone.utc)
    d2 = datetime(1999, 3, 2, 12, 0, tzinfo=timezone.utc)
    _add_doc(conn, f"{tag}-1.txt", status="pending", uploaded_at=d1)
    _add_doc(conn, f"{tag}-2.txt", status="ready", uploaded_at=d1)
    _add_doc(conn, f"{tag}-3.txt", status="failed", uploaded_at=d2)

    _, rows = reports.run(conn, "daily_uploads")
    day = {str(r[0]): r for r in rows}

    first = day["1999-03-01"]
    assert first[1] == 2, "当天入库数"
    assert (first[2], first[3], first[4]) == (1, 1, 0), "pending/ready/failed 分桶"
    assert first[5] == 2, "到 3-01 为止的累计"

    second = day["1999-03-02"]
    assert second[1] == 1
    assert (second[2], second[3], second[4]) == (0, 0, 1)
    assert second[5] == 3, "累计要把前一天算进来——over (order by day) 的意义"
