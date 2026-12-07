"""文档解析层：把上传的文件变成纯文本。

为什么单独一层：M2 之后所有东西——切片、embedding、检索、引用——都建立在
"一页/一段纯文本"上。解析这一层只有两个责任：拿到文本，或者在拿不到的时候
说清楚是哪一种拿不到。

两种失败必须分开：
- 文件本身坏了/不是 PDF → 调用方拿到 `ParseError`，回滚已落盘的文件，给 422
- 文本层是空的（扫描件） → 不是错误，返回空字符串，调用方标记 `status: no_text`

把扫描件也当异常抛，会让"批量导入 100 份"里 30 份扫描件全部失败重试，
而它们永远不会成功。空字符串是诚实的答案。
"""
from __future__ import annotations

from pathlib import Path

from pypdf import PdfReader


class ParseError(Exception):
    """解析不出来。带文件名，因为调用方往往在批处理里，日志得能指认是哪个。"""


def parse_pdf(path: str | Path) -> str:
    """抽出 PDF 的文本层，按页序拼接，页间空一行。

    不做 OCR：扫描件会返回空字符串，这是已知限制，不在这里猜（见 NOTES）。
    页间用 `\\n\\n` 而不是 `\\n`，是因为切片时要能按页边界下刀，
    后面 `chunks.page_no` 就是靠这个还原出来的。
    """
    p = Path(path)
    if not p.is_file():
        raise ParseError(f"文件不存在: {p}")

    try:
        reader = PdfReader(str(p))
    except Exception as exc:  # pypdf 对坏文件抛的异常类型五花八门
        raise ParseError(f"不是可读的 PDF: {p.name} ({type(exc).__name__})") from exc

    # 加密的 PDF：先试空口令（大量"只设了权限、没设打开口令"的文件走这条）
    if reader.is_encrypted:
        try:
            reader.decrypt("")
        except Exception as exc:
            raise ParseError(f"PDF 已加密，需要口令: {p.name}") from exc

    pages: list[str] = []
    for i, page in enumerate(reader.pages, start=1):
        try:
            pages.append((page.extract_text() or "").strip())
        except Exception as exc:
            raise ParseError(f"第 {i} 页解析失败: {p.name} ({type(exc).__name__})") from exc

    return "\n\n".join(pages).strip()
