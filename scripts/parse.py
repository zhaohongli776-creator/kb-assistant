"""手工验证解析层的命令行：给一个真文件，看抽出什么。

测试里的样本是现场搓的，覆盖不到真实文件的怪癖（PDF 的 ToUnicode CMap、子集字体、
中文、多栏；Word 的表格合并、文本框、域代码）。改完解析逻辑，拿一个真文件跑这个脚本，
比看测试报告更接近真相。

用法：
    python scripts/parse.py "D:\\path\\file.pdf"          # 前 400 字
    python scripts/parse.py "D:\\path\\file.docx" --chars 2000
    python scripts/parse.py "D:\\path\\file.pdf" --stat   # 只报统计，不打印正文
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import parsers  # noqa: E402


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)

    args = [a for a in argv[1:] if not a.startswith("--")]
    if not args:
        print(__doc__)
        return 2

    target = Path(args[0])
    chars = 400
    if "--chars" in argv:
        chars = int(argv[argv.index("--chars") + 1])
    stat_only = "--stat" in argv

    try:
        text = parsers.parse(target)
    except parsers.ParseError as exc:
        print(f"解析失败：{exc}")
        return 1

    blocks = [b for b in text.split("\n\n") if b.strip()]
    # "块"而不是"页"：PDF 一块是一页，Word 一块是一段或一张表，两者共用这个口径
    print(f"文件：{target.name}   格式：{target.suffix.lower()}")
    print(f"字符：{len(text)}   块：{len(blocks)}   平均每块：{len(text) // max(len(blocks), 1)} 字")
    if stat_only:
        return 0
    if not text:
        print("\n[空文本] PDF 多半是扫描件；Word 多半是只剩图或文本框。M2 不处理，标记 status: no_text。")
        return 0

    print(f"\n--- 前 {chars} 字 ---")
    print(text[:chars])
    if len(text) > chars:
        print(f"\n[... 还有 {len(text) - chars} 字]")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
