"""报表查询的装载与执行（W2 的 12-03）。

三条查询住在 `sql/reports.sql`，本模块只管四件事：读文件、按名字取、跑、排版。
测试（tests/test_reports.py）和命令行共用这里的装载逻辑——SQL 全文只存在于一个地方，
避免"文件里改了、Python 里的拷贝没改"这种最没技术含量的漂移。
"""
from __future__ import annotations

import re
import sys
import unicodedata
from contextlib import closing
from pathlib import Path

SQL_FILE = Path(__file__).with_name("sql") / "reports.sql"

# `-- @@ report: <名字>` 是分隔标记，名字取非空白连续串。
_MARKER = re.compile(r"^-- @@\s*report:\s*(\S+)\s*$", re.MULTILINE)


def load(path: Path | str | None = None) -> dict[str, str]:
    """把 sql/reports.sql 切成 {名字: 单条 SQL}。

    文件里 -- 开头的说明行留在 SQL 体内不删：psycopg 发过去的整段文本里
    注释是无害的，而留在里面意味着报错时从行号能直接对回文件。
    """
    text = Path(path or SQL_FILE).read_text(encoding="utf-8")
    parts = _MARKER.split(text)
    reports: dict[str, str] = {}
    # parts[0] 是首个标记之前的文件头说明，跳过；之后 (name, body) 成对出现。
    for i in range(1, len(parts), 2):
        name = parts[i]
        body = parts[i + 1].strip()
        if not body:
            raise ValueError(f"sql 里 `{name}` 是空的：标记后面没有语句")
        reports[name] = body
    if not reports:
        raise ValueError(f"{path or SQL_FILE} 里没找到任何 `-- @@ report:` 标记")
    return reports


def run(conn, name: str, sqls: dict[str, str] | None = None) -> tuple[list[str], list[tuple]]:
    """在给定连接上跑一条报表，返回 (列名, 行)。不 commit——查询不改数据。"""
    sqls = sqls or load()
    if name not in sqls:
        raise KeyError(f"没有名为 {name!r} 的报表，现有：{', '.join(sqls)}")
    with conn.cursor() as cur:
        cur.execute(sqls[name])
        columns = [d.name for d in cur.description or []]
        rows = cur.fetchall() if cur.description else []
    return columns, rows


def _width(text: str) -> int:
    """终端显示宽度：中日韩全角字符占两格，`len()` 只算一格。"""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def _cell(value) -> str:
    if value is None:
        return "-"
    text = str(value)
    return text if len(text) <= 42 else text[:41] + "…"


def _pad(text: str, width: int) -> str:
    return text + " " * max(0, width - _width(text))


def render(columns: list[str], rows: list[tuple]) -> str:
    """极简等宽表。够用就行——真要看图，接 DBeaver 比在终端里画框强。"""
    if not columns:
        return "(无结果集)"
    body = [[_cell(v) for v in row] for row in rows]
    widths = [
        max(_width(str(col)), *(_width(r[i]) for r in body)) if body else _width(str(col))
        for i, col in enumerate(columns)
    ]
    line = "  ".join(_pad(str(col), w) for col, w in zip(columns, widths))
    sep = "  ".join("-" * w for w in widths)
    out = [line, sep]
    out += ["  ".join(_pad(c, w) for c, w in zip(row, widths)) for row in body]
    out.append(f"({len(rows)} 行)")
    return "\n".join(out)


def main(argv: list[str]) -> int:
    sqls = load()
    names = [a for a in argv[1:]] or list(sqls)
    if names == ["--list"]:
        print("\n".join(sqls))
        return 0

    import db  # noqa: PLC0415

    print(f"库：{db.mask()}")
    with closing(db.connect()) as conn:
        for name in names:
            columns, rows = run(conn, name, sqls)
            print(f"\n=== {name} ===")
            print(render(columns, rows))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
