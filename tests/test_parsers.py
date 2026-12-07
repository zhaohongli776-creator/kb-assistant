"""解析层的测试。

样本 PDF 是现场搓出来的，不是仓库里的二进制文件：`_build_pdf` 拼一个最小
合法 PDF，xref 偏移量当场算。好处是测试自给自足、能精确控制"两页""空文本"
这些形态，也不必往 git 里塞二进制。坏消息是它只覆盖文本层，覆盖不到真实
PDF 里那些奇怪的编码——真实文件靠 `scripts/parse.py` 手工验一次。
"""
from __future__ import annotations

import pytest

from parsers import ParseError, parse_pdf


def _build_pdf(texts: list[str]) -> bytes:
    """最小可用 PDF：每页一个 Helvetica 文本对象。"""
    n = len(texts)
    font_id = 3 + 2 * n
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(n))

    objects: dict[int, bytes] = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: f"<< /Type /Pages /Kids [{kids}] /Count {n} >>".encode(),
    }
    for i, text in enumerate(texts):
        page_id, content_id = 3 + 2 * i, 4 + 2 * i
        stream = f"BT /F1 18 Tf 20 100 Td ({text}) Tj ET".encode()
        objects[page_id] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {content_id} 0 R >>"
        ).encode()
        objects[content_id] = b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream"
    objects[font_id] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"

    buf = bytearray(b"%PDF-1.4\n")
    offsets: dict[int, int] = {}
    for oid in sorted(objects):
        offsets[oid] = len(buf)
        buf += b"%d 0 obj\n" % oid + objects[oid] + b"\nendobj\n"

    xref_pos = len(buf)
    size = max(objects) + 1
    buf += b"xref\n0 %d\n" % size + b"0000000000 65535 f \n"
    for oid in range(1, size):
        buf += b"%010d 00000 n \n" % offsets[oid]
    buf += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (size, xref_pos)
    return bytes(buf)


def test_parse_pdf_extracts_text_layer(tmp_path):
    """最基本的路径：文字在文本层里，就该原样抽出来。"""
    pdf = tmp_path / "hello.pdf"
    pdf.write_bytes(_build_pdf(["Hello PDF"]))
    assert parse_pdf(pdf) == "Hello PDF"


def test_parse_pdf_joins_pages_with_blank_line(tmp_path):
    """页间用空行，不是换行：切片时要靠这个标记还原 page_no。"""
    pdf = tmp_path / "two.pdf"
    pdf.write_bytes(_build_pdf(["Alpha", "Beta"]))
    assert parse_pdf(pdf) == "Alpha\n\nBeta"


def test_parse_pdf_returns_empty_string_for_no_text(tmp_path):
    """扫描件的等价形态：没有文本层。空字符串是答案，不是异常。

    抛异常会让批量导入时 30 份扫描件全部失败重试，而它们永远不会成功。
    """
    pdf = tmp_path / "blank.pdf"
    pdf.write_bytes(_build_pdf(["", ""]))
    assert parse_pdf(pdf) == ""


def test_parse_pdf_rejects_non_pdf_bytes(tmp_path):
    """名字叫 .pdf 不代表是 PDF。调用方要能据此回滚已落盘的文件。"""
    pdf = tmp_path / "junk.pdf"
    pdf.write_bytes(b"this is not a pdf at all\n")
    with pytest.raises(ParseError) as exc:
        parse_pdf(pdf)
    assert "junk.pdf" in str(exc.value)


def test_parse_pdf_rejects_missing_file(tmp_path):
    """路径先判存在，别把 FileNotFoundError 漏给上层当 500。"""
    with pytest.raises(ParseError) as exc:
        parse_pdf(tmp_path / "nope.pdf")
    assert "nope.pdf" in str(exc.value)
