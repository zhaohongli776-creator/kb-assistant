"""录制演示前重置演示文档：删库行（切片级联）+ 删磁盘文件，支持反复重录。

为什么要有这个脚本：文件名全库唯一，重录第二遍上传会撞 409；上一次拍的残留
留在库里，`peek.py` 的统计就会混进旧数据。W1 录了 5 次才过，每次手动清库都
要多花两分钟，还容易漏。

用法：
    python scripts/demo_prep.py w3-demo.docx     # 删掉这份文档的库行与磁盘文件
    python scripts/demo_prep.py --list           # 只列当前文档，不动
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import db  # noqa: E402
from repo import PgRepo  # noqa: E402

UPLOADS = ROOT / "uploads"


def reset(repo: PgRepo, filename: str) -> tuple[int, int]:
    """删同名的所有库行，再按上传命名规则 `{uuid}_{原名}` 删磁盘文件。"""
    rows = [row for row in repo.list(200) if row["filename"] == filename]
    for row in rows:
        repo.delete(row["id"])  # 切片走外键级联
    files = list(UPLOADS.glob(f"*_{filename}"))
    for path in files:
        path.unlink(missing_ok=True)
    return len(rows), len(files)


def main(argv: list[str]) -> int:
    repo = PgRepo()
    if len(argv) < 2 or argv[1] == "--list":
        print(f"库：{db.mask()}")
        for row in repo.list(200):
            print(f"  id {row['id']:>5}  {row['status']:<10}  {row['filename']}")
        return 0

    docs, files = reset(repo, argv[1])
    print(f"已重置 {argv[1]}：删库行 {docs} 条、磁盘文件 {files} 个")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
