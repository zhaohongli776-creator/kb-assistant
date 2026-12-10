"""仓库层：同一套接口两种实现——PostgreSQL（生产）与内存（测试）。

这样接口测试不需要数据库也能跑绿（M1 的 D4），而生产路径仍然是真库。
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
from typing import Protocol


class DuplicateFilename(Exception):
    """文件名唯一性冲突 → 映射成 HTTP 409。"""


class DocRepo(Protocol):
    def create(self, filename: str, size_bytes: int, stored_path: str | None = None) -> dict: ...
    def list(self, limit: int = 50) -> list[dict]: ...
    def get(self, doc_id: int) -> dict | None: ...
    def delete(self, doc_id: int) -> bool: ...
    def replace_chunks(self, doc_id: int, status: str, chunks: list[dict]) -> None: ...
    def chunks_of(self, doc_id: int) -> list[dict]: ...


class InMemoryRepo:
    """测试用：行为与 PgRepo 对齐（含唯一约束与时间戳）。"""

    def __init__(self) -> None:
        self._rows: dict[int, dict] = {}
        self._chunks: dict[int, list[dict]] = {}
        self._next_id = 1
        self._names: set[str] = set()

    def create(self, filename: str, size_bytes: int, stored_path: str | None = None) -> dict:
        if filename in self._names:
            raise DuplicateFilename(filename)
        row = {
            "id": self._next_id,
            "filename": filename,
            "size_bytes": size_bytes,
            "status": "pending",
            "uploaded_at": datetime.now(timezone.utc),
            "stored_path": stored_path,
        }
        self._next_id += 1
        self._names.add(filename)
        self._rows[row["id"]] = row
        return row

    def list(self, limit: int = 50) -> list[dict]:
        return sorted(self._rows.values(), key=lambda r: r["id"], reverse=True)[:limit]

    def get(self, doc_id: int) -> dict | None:
        return self._rows.get(doc_id)

    def delete(self, doc_id: int) -> bool:
        row = self._rows.pop(doc_id, None)
        if row is None:
            return False
        self._chunks.pop(doc_id, None)
        self._names.discard(row["filename"])
        return True

    # 内存实现也要有切片，否则上传链的测试只能测到"接口返回 201"，
    # 测不到"切片真的写进去了"——那正是 W3 要验的东西。
    def replace_chunks(self, doc_id: int, status: str, chunks: list[dict]) -> None:
        row = self._rows.get(doc_id)
        if row is None:
            raise KeyError(f"文档不存在: {doc_id}")
        row["status"] = status
        self._chunks[doc_id] = [dict(chunk) for chunk in chunks]

    def chunks_of(self, doc_id: int) -> list[dict]:
        return [dict(chunk) for chunk in self._chunks.get(doc_id, [])]


class PgRepo:
    """生产用：documents 表读写。"""

    def __init__(self, conn_factory=None) -> None:
        from db import connect  # noqa: PLC0415

        self._connect = conn_factory or connect

    def _run(self, sql: str, params: tuple = (), fetch: str | None = None):
        # 三个坑一起钉死：
        # 1) psycopg 的 `with conn:` 只提交事务、不关连接 → 用 closing() 显式关；
        # 2) `return` 不能写在 with 块里，否则跳过 commit，事务被回滚（2026-11-21 实测踩到）；
        # 3) 异常路径也要回滚，别把失败的连接留在事务里。
        with closing(self._connect()) as conn:
            try:
                with conn.cursor() as cur:
                    cur.execute(sql, params)
                    if fetch == "one":
                        result = cur.fetchone()
                    elif fetch == "all":
                        result = cur.fetchall()
                    else:
                        result = None
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
        return result

    @staticmethod
    def _row(r) -> dict:
        return {
            "id": r[0],
            "filename": r[1],
            "size_bytes": r[2],
            "status": r[3],
            "uploaded_at": r[4],
            # 容错：老驱动/测试桩可能只回 5 列，缺列按 None 处理
            "stored_path": r[5] if len(r) > 5 else None,
        }

    _COLS = "id, filename, size_bytes, status, uploaded_at, stored_path"

    def create(self, filename: str, size_bytes: int, stored_path: str | None = None) -> dict:
        import psycopg  # noqa: PLC0415

        try:
            r = self._run(
                "insert into documents (filename, size_bytes, stored_path) "
                f"values (%s, %s, %s) returning {self._COLS}",
                (filename, size_bytes, stored_path),
                fetch="one",
            )
        except psycopg.errors.UniqueViolation as exc:  # 唯一约束 → 409
            raise DuplicateFilename(filename) from exc
        return self._row(r)

    def list(self, limit: int = 50) -> list[dict]:
        rows = self._run(
            f"select {self._COLS} from documents order by id desc limit %s",
            (limit,),
            fetch="all",
        )
        return [self._row(r) for r in rows or []]

    def get(self, doc_id: int) -> dict | None:
        r = self._run(
            f"select {self._COLS} from documents where id = %s",
            (doc_id,),
            fetch="one",
        )
        return self._row(r) if r else None

    def delete(self, doc_id: int) -> bool:
        r = self._run("delete from documents where id = %s returning id", (doc_id,), fetch="one")
        return r is not None

    # ---- W3/D4：切片写入 ----

    def replace_chunks(self, doc_id: int, status: str, chunks: list[dict]) -> None:
        """整份文档的切片与状态一次写完：删旧 → 插新 → 改 status，同一个事务。

        为什么先删后插：切片策略每调一次就要重切一遍，只插会撞
        `unique (document_id, chunk_index)`。也不能"只在没有切片时插"，
        那样策略改了永远不生效。删除范围限定在这一份文档，碰不到别人。
        """
        with closing(self._connect()) as conn:
            try:
                with conn.cursor() as cur:
                    cur.execute("delete from chunks where document_id = %s", (doc_id,))
                    if chunks:
                        cur.executemany(
                            "insert into chunks"
                            " (document_id, chunk_index, content, char_count, page_no)"
                            " values (%s, %s, %s, %s, %s)",
                            [
                                (
                                    doc_id,
                                    c["chunk_index"],
                                    c["content"],
                                    c["char_count"],
                                    c.get("page_no"),
                                )
                                for c in chunks
                            ],
                        )
                    cur.execute(
                        "update documents set status = %s where id = %s", (status, doc_id)
                    )
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    def chunks_of(self, doc_id: int) -> list[dict]:
        rows = self._run(
            "select chunk_index, content, char_count, page_no from chunks"
            " where document_id = %s order by chunk_index",
            (doc_id,),
            fetch="all",
        )
        return [
            {"chunk_index": r[0], "content": r[1], "char_count": r[2], "page_no": r[3]}
            for r in rows or []
        ]

    # ---- W2/D4：切片聚合查询（只读，不进 InMemoryRepo：内存实现没有切片概念）----
    #
    # 三个查询都是在回答"切片层到底长什么样"，它们是 W3 切片器和 W4 检索的前置眼睛：
    # 没有它们，切片策略改一次就只能靠肉眼翻数据。

    def document_stats(self, limit: int = 50) -> list[dict]:
        """每份文档的切片数与字符总量。

        LEFT JOIN 是刻意的：`inner join` 会把还没切片的文档整行吞掉，
        于是"哪些文档漏切了"这个最该被看见的问题恰好看不见。
        """
        rows = self._run(
            """
            select d.id, d.filename,
                   count(c.id)                as chunk_count,
                   coalesce(sum(c.char_count), 0) as total_chars
            from documents d
            left join chunks c on c.document_id = d.id
            group by d.id, d.filename
            order by chunk_count desc, d.id desc
            limit %s
            """,
            (limit,),
            fetch="all",
        )
        return [
            {"id": r[0], "filename": r[1], "chunk_count": int(r[2]), "total_chars": int(r[3])}
            for r in rows or []
        ]

    def first_chunk_previews(self, limit: int = 20) -> list[dict]:
        """每份文档的首片预览，用于列表页"这段文档讲什么"。

        distinct on 取每组第一行：按 (document_id, chunk_index) 排序，
        拿到的一定是 chunk_index 最小的那片，不是随机一片。
        """
        rows = self._run(
            """
            select distinct on (c.document_id)
                   c.document_id, d.filename, c.chunk_index,
                   left(c.content, 80) as preview, c.char_count
            from chunks c
            join documents d on d.id = c.document_id
            order by c.document_id, c.chunk_index
            limit %s
            """,
            (limit,),
            fetch="all",
        )
        return [
            {
                "document_id": r[0],
                "filename": r[1],
                "chunk_index": r[2],
                "preview": r[3],
                "char_count": r[4],
            }
            for r in rows or []
        ]

    def chunk_size_histogram(self, document_id: int | None = None) -> list[dict]:
        """切片长度分布，按四档分类计数。

        分档而不是求平均：平均 600 字可以是"每片 600"，也可以是"一半 100 一半 1100"，
        后者会让检索的召回质量完全走样，而这个差别只有分布能看出来。
        """
        rows = self._run(
            """
            select case
                     when char_count <  200 then '<200'
                     when char_count <  500 then '200-500'
                     when char_count < 1000 then '500-1000'
                     else '>1000'
                   end as bucket,
                   count(*) as chunks,
                   coalesce(sum(char_count), 0) as chars
            from chunks
            where (%s::bigint is null or document_id = %s)
            group by 1
            order by min(char_count)
            """,
            (document_id, document_id),
            fetch="all",
        )
        return [{"bucket": r[0], "chunks": int(r[1]), "chars": int(r[2])} for r in rows or []]
