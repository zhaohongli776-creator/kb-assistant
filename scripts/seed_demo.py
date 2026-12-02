"""给 sql/reports.sql 造演示数据（W2 的 12-03）。

为什么要有这个脚本：三条报表在只有 1 行数据的库上跑出来的结果毫无说服力——
"按扩展名汇总"只有一行、"每天入库量"只有一天、"没切片的文档"只有一条。
没有 20 条形态各异的假数据，你没法证明 left join + having count(c.id) = 0 是对的。

数据全部以 `seed-` 开头，所以随时能一把清掉，不碰你自己的演示记录（`0-demo.txt`）。
数值是算出来的、不是随机的：同一个脚本跑两遍，报表明细一模一样，截图与笔记才对得上。

用法：
    python scripts/seed_demo.py                 # 清掉旧的 seed- 行，灌 20 条
    python scripts/seed_demo.py --slice 3       # 再给前 3 条各插 2 片（验证 Q1 从 20 变 17）
    python scripts/seed_demo.py --clear        # 只清理
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from contextlib import closing  # noqa: E402

import db  # noqa: E402

PREFIX = "seed-"
TOPICS = ["q3-review", "budget", "roadmap", "kb-spec", "meeting-notes"]
# 7 种后缀循环，其中 None = 没有扩展名（专门喂给 by_extension 的 case 分支）
TYPES: list[str | None] = ["pdf", "docx", "md", "txt", "pptx", "csv", None]
STATUSES = ["pending", "ready", "ready", "failed"]


def _rows(count: int) -> list[tuple[str, int, str, int]]:
    """(filename, size_bytes, status, days_ago) —— 确定性生成，不用 random。"""
    out = []
    for i in range(1, count + 1):
        k = i - 1
        ext = TYPES[k % len(TYPES)]
        topic = TOPICS[k % len(TOPICS)]
        filename = f"{PREFIX}{i:02d}-{topic}" + (f".{ext}" if ext else "")
        size = i * 137_000 + 4_096  # 141KB → 2.7MB 均匀铺开，pg_size_pretty 才有梯度
        out.append((filename, size, STATUSES[k % len(STATUSES)], k // 4))
    return out


def clear(conn) -> int:
    with conn.cursor() as cur:
        cur.execute("delete from documents where filename like %s", (PREFIX + "%",))
        removed = cur.rowcount
    conn.commit()
    return removed


def seed(conn, count: int = 20, slice_docs: int = 0) -> tuple[int, int]:
    clear(conn)
    ids: list[int] = []
    with conn.cursor() as cur:
        for filename, size, status, days_ago in _rows(count):
            cur.execute(
                "insert into documents (filename, size_bytes, status, uploaded_at)"
                " values (%s, %s, %s, now() - make_interval(days => %s))"
                " returning id",
                (filename, size, status, days_ago),
            )
            ids.append(cur.fetchone()[0])
    conn.commit()

    chunks = 0
    if slice_docs:
        with conn.cursor() as cur:
            for doc_id in ids[:slice_docs]:
                for idx in range(2):
                    content = f"第 {idx + 1} 片：这一片存在的唯一目的是让 Q1 少返回一条"
                    cur.execute(
                        "insert into chunks (document_id, chunk_index, content, char_count, page_no)"
                        " values (%s, %s, %s, %s, %s)",
                        (doc_id, idx, content, len(content), idx + 1),
                    )
                    chunks += 1
        conn.commit()
    return len(ids), chunks


def main(argv: list[str]) -> int:
    args = argv[1:]
    if "--clear" in args:
        with closing(db.connect()) as conn:
            print(f"清理 {clear(conn)} 行 {PREFIX}*")
        return 0

    count, slice_docs = 20, 0
    if "--slice" in args:
        slice_docs = int(args[args.index("--slice") + 1])
    with closing(db.connect()) as conn:
        docs, chunks = seed(conn, count, slice_docs)
        with conn.cursor() as cur:
            cur.execute("select count(*) from documents")
            total_docs = cur.fetchone()[0]
            cur.execute("select count(*) from chunks")
            total_chunks = cur.fetchone()[0]
    print(f"库：{db.mask()}")
    print(f"灌入 {docs} 条 {PREFIX}* 文档，插入 {chunks} 条切片")
    print(f"现况：documents {total_docs} 行 · chunks {total_chunks} 行")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
