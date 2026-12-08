"""解析层的测试。

样本 PDF 是现场搓出来的，不是仓库里的二进制文件：`_build_pdf` 拼一个最小
合法 PDF，xref 偏移量当场算。好处是测试自给自足、能精确控制"两页""空文本"
这些形态，也不必往 git 里塞二进制。坏消息是它只覆盖文本层，覆盖不到真实
PDF 里那些奇怪的编码——真实文件靠 `scripts/parse.py` 手工验一次。

docx 的样本反过来：直接用 python-docx 生成再读回来（`_build_docx`）。
用同一个库造样本确实有点像自己验自己，但这里验的是"读"不是"写"，
而 .docx 是公开的 OOXML 格式，风险可接受——真实的 Word 文件同样靠 CLI 手验。
"""
from __future__ import annotations

import docx
import pytest

from parsers import ParseError, parse, parse_docx, parse_pdf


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


def _build_docx(tmp_path, blocks: list[tuple[str, object]], name: str = "sample.docx"):
    """用 python-docx 生成样本。blocks 里 ("p", 文本) 是段落，("t", 二维列表) 是表格。"""
    document = docx.Document()
    for kind, payload in blocks:
        if kind == "p":
            document.add_paragraph(payload)  # type: ignore[arg-type]
        else:
            rows = payload  # type: ignore[assignment]
            table = document.add_table(rows=len(rows), cols=len(rows[0]))
            for r, row in enumerate(rows):
                for c, cell in enumerate(row):
                    table.cell(r, c).text = cell
    path = tmp_path / name
    document.save(str(path))
    return path


def test_parse_docx_extracts_paragraphs(tmp_path):
    """段落一块一段，块间空行——和 PDF 同一个分隔符，下游切片器不用分支。"""
    path = _build_docx(tmp_path, [("p", "第一段"), ("p", "第二段")])
    assert parse_docx(path) == "第一段\n\n第二段"


def test_parse_docx_keeps_body_order_of_tables(tmp_path):
    """表格不能丢，顺序也不能乱。

    这是不用 `document.paragraphs` 的理由：它只给段落，表格整张消失，
    而"指标 | 值 / 召回率 | 0.82"这种内容恰恰只在表格里。
    """
    path = _build_docx(
        tmp_path,
        [
            ("p", "引言"),
            ("t", [["指标", "值"], ["召回率", "0.82"]]),
            ("p", "结论"),
        ],
    )
    assert parse_docx(path) == "引言\n\n指标 | 值\n召回率 | 0.82\n\n结论"


def test_parse_docx_skips_blank_paragraphs_and_rows(tmp_path):
    """空段落只是 Word 里的间距，全空的行同理，都不该制造空块。

    尾随空单元格也不留分隔符：`甲 |` 后面那个竖线没有对应内容，纯文本里是噪音。
    """
    path = _build_docx(
        tmp_path,
        [("p", "有字"), ("p", "   "), ("t", [["甲", ""], ["", ""]]), ("p", "收尾")],
    )
    assert parse_docx(path) == "有字\n\n甲\n\n收尾"


def test_parse_docx_rejects_non_docx_bytes(tmp_path):
    """扩展名叫 .docx 不代表是 OOXML 包。调用方据此回滚已落盘的文件。"""
    bad = tmp_path / "junk.docx"
    bad.write_bytes(b"not a zip container at all\n")
    with pytest.raises(ParseError) as exc:
        parse_docx(bad)
    assert "junk.docx" in str(exc.value)


def test_parse_dispatches_by_suffix_and_explains_legacy_doc(tmp_path):
    """上传链只调 parse()，格式分支全在 parsers 里；老 .doc 要给能照做的提示。"""
    assert parse(_build_docx(tmp_path, [("p", "hi")])) == "hi"

    legacy = tmp_path / "old.doc"
    legacy.write_bytes(b"\xd0\xcf\x11\xe0")  # OLE 头的头四个字节
    with pytest.raises(ParseError) as exc:
        parse(legacy)
    message = str(exc.value)
    assert ".docx" in message and "另存为" in message

    unknown = tmp_path / "note.txt"
    unknown.write_text("hello", encoding="utf-8")
    with pytest.raises(ParseError) as exc:
        parse(unknown)
    assert ".txt" in str(exc.value)
