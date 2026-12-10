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
import openpyxl
import pytest

from parsers import ParseError, parse, parse_blocks, parse_docx, parse_pdf, parse_xlsx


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

    unknown = tmp_path / "note.rtf"
    unknown.write_text("hello", encoding="utf-8")
    with pytest.raises(ParseError) as exc:
        parse(unknown)
    assert ".rtf" in str(exc.value)


def _build_xlsx(tmp_path, sheets: list[tuple[str, list[list[object]]]], name: str = "sample.xlsx"):
    """生成样本工作簿。sheets 里 (sheet 名, 行列表)，空行传 [None, None]。"""
    wb = openpyxl.Workbook()
    wb.remove(wb.active)  # 去掉默认那张空 Sheet，免得干扰"空 sheet 跳过"的断言
    for title, rows in sheets:
        ws = wb.create_sheet(title)
        for row in rows:
            ws.append(row)
    path = tmp_path / name
    wb.save(str(path))
    return path


def test_parse_xlsx_renders_one_line_per_row(tmp_path):
    """一行源表 = 一行文本，单元格间 ` | `，和 Word 表格同一个形状。

    整数不能带 .0：openpyxl 把 4800 读成 float，直接 str 会变成 "4800.0"，
    检索"4800"就命中不了。
    """
    path = _build_xlsx(
        tmp_path,
        [("Sheet", [["材料", "数量", "单价"], ["钢筋", 12, 4800]])],
    )
    assert parse_xlsx(path) == "[sheet: Sheet]\n材料 | 数量 | 单价\n钢筋 | 12 | 4800"


def test_parse_xlsx_labels_sheets_and_skips_empty_ones(tmp_path):
    """多 sheet 要标出处，空 sheet 不产出空块。

    企业 Excel 常年是"汇总/明细/参数"多页，切片里不知道它出自哪张表，
    就没法回答"这个数在哪一页"。
    """
    path = _build_xlsx(
        tmp_path,
        [
            ("汇总", [["项", "额"], ["总价", 1200]]),
            ("空表", []),
            ("明细", [["编号", "名称"], [1, "钢筋"]]),
        ],
    )
    assert parse_xlsx(path) == (
        "[sheet: 汇总]\n项 | 额\n总价 | 1200"
        "\n\n"
        "[sheet: 明细]\n编号 | 名称\n1 | 钢筋"
    )


def test_parse_xlsx_trims_blank_rows_and_trailing_cells(tmp_path):
    """空行不产块，尾部空列不产竖线——纯文本里那都是噪音。"""
    path = _build_xlsx(
        tmp_path,
        [("Sheet", [["项目", "值"], [None, None], ["钢筋", 12, None, None]])],
    )
    assert parse_xlsx(path) == "[sheet: Sheet]\n项目 | 值\n钢筋 | 12"


def test_parse_xlsx_fills_merged_cells(tmp_path):
    """合并单元格：纵向的铺平，整行横向的只留一份。

    纵向合并不铺平会丢语义：`钢筋 | 12` 和空着的那行，看不出两行同属一类。
    整行横向合并铺平则是纯噪音——真实文件里见过同一个标题重复 5 遍。
    """
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "参数"
    ws["A1"] = "材料参数"
    ws.merge_cells("A1:C1")  # 横跨全表的大标题
    ws["A2"] = "钢筋"
    ws.merge_cells("A2:A3")  # 一个分类值管两行
    ws["B2"], ws["C2"] = 12, 4800
    ws["B3"], ws["C3"] = 8, 4100
    path = tmp_path / "merged.xlsx"
    wb.save(str(path))

    assert parse_xlsx(path) == (
        "[sheet: 参数]\n材料参数\n钢筋 | 12 | 4800\n钢筋 | 8 | 4100"
    )


def test_parse_xlsx_falls_back_to_formulas_without_cached_values(tmp_path):
    """值缓存缺失时退到公式文本。

    Excel 只有自己算过一次才把结果写进文件；程序生成、从没被 Excel 打开过的
    工作簿，data_only=True 读出来全是空。这时给公式，比让人以为文件是空的强。
    """
    path = _build_xlsx(tmp_path, [("Sheet", [["合计"], ["=1+1"]])])
    assert "=1+1" in parse_xlsx(path)


def test_parse_xlsx_rejects_non_xlsx_bytes(tmp_path):
    """扩展名叫 .xlsx 不代表是 OOXML 包。"""
    bad = tmp_path / "junk.xlsx"
    bad.write_bytes(b"definitely not a zip\n")
    with pytest.raises(ParseError) as exc:
        parse_xlsx(bad)
    assert "junk.xlsx" in str(exc.value)


# ---------------------------------------------------------------- 结构块
#
# parse_blocks 是切片器的入口。块的区别不只是文字：页要带 page_no，
# 表要能被切片器认出表头，sheet 要带表名。下面四条钉的是这些结构信息。


def test_parse_blocks_keeps_pdf_page_numbers(tmp_path):
    pdf = tmp_path / "pages.pdf"
    pdf.write_bytes(_build_pdf(["Alpha", "Beta"]))
    blocks = parse_blocks(pdf)
    assert [(b.kind, b.page_no, b.text) for b in blocks] == [
        ("page", 1, "Alpha"),
        ("page", 2, "Beta"),
    ]


def test_parse_blocks_marks_docx_tables(tmp_path):
    path = _build_docx(
        tmp_path, [("p", "引言"), ("t", [["指标", "值"], ["召回率", "0.82"]])]
    )
    blocks = parse_blocks(path)
    assert [b.kind for b in blocks] == ["paragraph", "table"]
    assert blocks[1].text == "指标 | 值\n召回率 | 0.82"


def test_parse_blocks_labels_xlsx_sheets(tmp_path):
    path = _build_xlsx(tmp_path, [("汇总", [["项", "额"], ["总价", 1200]])])
    blocks = parse_blocks(path)
    assert len(blocks) == 1
    assert (blocks[0].kind, blocks[0].sheet) == ("sheet", "汇总")
    assert blocks[0].text == "项 | 额\n总价 | 1200"


def test_parse_blocks_splits_plain_text_on_blank_lines(tmp_path):
    path = tmp_path / "note.md"
    path.write_text("# 标题\n\n正文第一段\n\n正文第二段", encoding="utf-8")
    blocks = parse_blocks(path)
    assert [b.text for b in blocks] == ["# 标题", "正文第一段", "正文第二段"]
    assert all(b.kind == "paragraph" for b in blocks)


def test_parse_blocks_decodes_gbk_text(tmp_path):
    """Windows 记事本导出的 txt 常是 GBK，不是 UTF-8。"""
    path = tmp_path / "gbk.txt"
    path.write_bytes("中文编码".encode("gbk"))
    assert parse_blocks(path)[0].text == "中文编码"
