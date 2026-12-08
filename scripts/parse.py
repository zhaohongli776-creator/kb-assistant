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


def _suggest_candidates(directory: Path, limit: int = 5) -> None:
    """文件不存在时列一下同目录里能解析的。

    加这个是因为我自己在文档里写过 `python scripts/parse.py "任意.docx"`，
    结果有人直接原样粘进来跑——占位符得靠环境自己指出真名，不能指望人翻译。
    """
    try:
        found = sorted(
            p.name
            for p in directory.iterdir()
            if p.is_file() and p.suffix.lower() in parsers.SUPPORTED_SUFFIXES
        )
    except OSError:
        return
    if not found:
        print(f"（{directory.resolve()} 下没有 {'/'.join(sorted(parsers.SUPPORTED_SUFFIXES))} 文件，把真实路径给它）")
        return
    print("这个目录下能解析的：")
    for name in found[:limit]:
        print(f"  {name}")
    if len(found) > limit:
        print(f"  ……还有 {len(found) - limit} 个")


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

    if not target.is_file():
        print(f"文件不存在：{target.resolve()}")
        _suggest_candidates(target.parent if str(target.parent) else Path("."))
        return 1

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
