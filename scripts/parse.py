"""手工验证解析层的命令行：给一个真文件，看抽出什么。

测试里的 PDF 是现场搓的，覆盖不到真实文件的编码怪癖（ToUnicode CMap、子集字体、
中文、多栏）。改完解析逻辑，拿一个真 PDF 跑这个脚本，比看测试报告更接近真相。

用法：
    python scripts/parse.py "D:\\path\\file.pdf"          # 前 400 字
    python scripts/parse.py "D:\\path\\file.pdf" --chars 2000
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
        text = parsers.parse_pdf(target)
    except parsers.ParseError as exc:
        print(f"解析失败：{exc}")
        return 1

    blocks = [b for b in text.split("\n\n") if b.strip()]
    print(f"文件：{target.name}")
    print(f"字符：{len(text)}   块（页）：{len(blocks)}   平均每块：{len(text) // max(len(blocks), 1)} 字")
    if stat_only:
        return 0
    if not text:
        print("\n[空文本层] 多半是扫描件。M2 不处理，标记 status: no_text。")
        return 0

    print(f"\n--- 前 {chars} 字 ---")
    print(text[:chars])
    if len(text) > chars:
        print(f"\n[... 还有 {len(text) - chars} 字]")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
