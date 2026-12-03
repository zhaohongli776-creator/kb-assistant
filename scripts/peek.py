"""切片层侦察：把 W2 的三个聚合查询打成人能看的样子。

    python scripts/peek.py             # 全库：文档切片数、首片预览、长度分布
    python scripts/peek.py --seed      # 造一份三片的演示文档（同名先删，可重复跑）
    python scripts/peek.py --clean     # 删掉演示文档

W3 写切片器之前，先有这份输出当基线；改一次策略就跑一次，看分布往哪挪。
"""
from __future__ import annotations

import sys
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Windows 控制台默认 GBK，中文统计输出会花成 `??`。显式切 UTF-8，管道里也正常。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import db  # noqa: E402
from repo import PgRepo  # noqa: E402

DEMO_NAME = "demo-chunks.txt"
DEMO_TEXT = "切片演示：这一段用来验证 chunks 表、级联删除与长度分布。"
DEMO_SIZES = (120, 340, 820)  # 分别落在 <200 / 200-500 / 500-1000 三档


def seed() -> int:
    repo = PgRepo()
    for row in repo.list(200):
        if row["filename"] == DEMO_NAME:
            repo.delete(row["id"])
    doc = repo.create(DEMO_NAME, sum(DEMO_SIZES))
    with closing(db.connect()) as conn:
        with conn.cursor() as cur:
            for idx, size in enumerate(DEMO_SIZES):
                body = (DEMO_TEXT * (size // len(DEMO_TEXT) + 1))[:size]
                cur.execute(
                    "insert into chunks (document_id, chunk_index, content, char_count)"
                    " values (%s, %s, %s, %s)",
                    (doc["id"], idx, body, len(body)),
                )
        conn.commit()
    print(f"演示文档 id={doc['id']} 文件名={DEMO_NAME} 切片={len(DEMO_SIZES)}")
    return doc["id"]


def clean() -> None:
    repo = PgRepo()
    gone = 0
    for row in repo.list(200):
        if row["filename"] == DEMO_NAME:
            repo.delete(row["id"])
            gone += 1
    print(f"已删除演示文档 {gone} 份")


def show() -> None:
    repo = PgRepo()
    print(f"schema: {db.mask()}")

    print("\n[1] 每份文档的切片数与字符量")
    print(f"{'id':>5}  {'chunks':>6}  {'chars':>8}  文件名")
    for r in repo.document_stats(20):
        print(f"{r['id']:>5}  {r['chunk_count']:>6}  {r['total_chars']:>8}  {r['filename']}")

    print("\n[2] 首片预览（chunk_index = 0）")
    previews = repo.first_chunk_previews(10)
    if not previews:
        print("  （库里还没有切片）")
    for p in previews:
        print(f"  doc {p['document_id']:>4} · #{p['chunk_index']} · {p['char_count']} 字 · {p['preview']}")

    print("\n[3] 切片长度分布（全库）")
    hist = repo.chunk_size_histogram()
    if not hist:
        print("  （没有切片）")
    for b in hist:
        print(f"  {b['bucket']:>10}: {b['chunks']:>4} 片 / {b['chars']:>8} 字")


if __name__ == "__main__":
    arg = sys.argv[1] if len(sys.argv) > 1 else ""
    if arg == "--seed":
        seed()
        show()
    elif arg == "--clean":
        clean()
    else:
        show()
