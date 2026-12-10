"""文档解析层：把上传的文件变成纯文本，以及切片器要的块。

为什么单独一层：M2 之后所有东西——切片、embedding、检索、引用——都建立在
"一页/一段纯文本"上。解析这一层只有两个责任：拿到文本，或者在拿不到的时候
说清楚是哪一种拿不到。

两种失败必须分开：
- 文件本身坏了/不是 PDF → 调用方拿到 `ParseError`，回滚已落盘的文件，给 422
- 文本层是空的（扫描件） → 不是错误，返回空字符串，调用方标记 `status: no_text`

把扫描件也当异常抛，会让"批量导入 100 份"里 30 份扫描件全部失败重试，
而它们永远不会成功。空字符串是诚实的答案。

对外两个入口：
- `parse(path)`：整份文件的纯文本。人看、日志看、老调用方看。
- `parse_blocks(path)`：带结构的块列表，给切片器。块自己记着来自哪一页、
  哪张表，切片器才能还原 `page_no`、给 Excel 每片重复表头。块是切片的输入单位。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, time as dtime
from pathlib import Path
from typing import Callable, Iterator

from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph
from openpyxl import load_workbook
from openpyxl.worksheet.worksheet import Worksheet
from pypdf import PdfReader

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class ParseError(Exception):
    """解析不出来。带文件名，因为调用方往往在批处理里，日志得能指认是哪个。"""


@dataclass(frozen=True)
class Block:
    """解析出来的一个结构块。切片器只看它，不看文件格式。

    kind 的四种取值：
    - page      PDF 的一页，`page_no` 从 1 开始
    - paragraph Word 的一段、纯文本/markdown 的一段，边界没有语义，可以自由合并
    - table     Word 的一张表，`text` 每行一条表格行，首行（或前几行）是表头
    - sheet     Excel 的一张工作表，`text` 每行一条表格行，`sheet` 是表名

    `text` 里不带 `[sheet: ...]` 这种标记，标记由渲染那一层加。切片器要拿
    `sheet` 字段去重复表头，不该从字符串里反解自己刚拼进去的东西。
    """

    text: str
    kind: str
    page_no: int | None = None
    sheet: str | None = None


def _render(block: Block) -> str:
    """块 → 纯文本。Excel 的块首补一行 `[sheet: 名]`，多页工作簿才答得出出处。"""
    if block.kind == "sheet" and block.sheet:
        return f"[sheet: {block.sheet}]\n{block.text}"
    return block.text


def render_text(blocks: list[Block]) -> str:
    """块列表 → 纯文本，与 `parse()` 的输出一致。

    给"已经拿到块、只要文本"的调用方用（例如 scripts/parse.py 要同时报
    块数和字数），避免为了拿文本把文件重新解析一遍。
    """
    return "\n\n".join(_render(block) for block in blocks).strip()


# ---------------------------------------------------------------- PDF

def _pdf_blocks(p: Path) -> list[Block]:
    """每页一块。页间在渲染时用空行分隔，切片器靠页边界还原 page_no。"""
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

    blocks: list[Block] = []
    for i, page in enumerate(reader.pages, start=1):
        try:
            text = (page.extract_text() or "").strip()
        except Exception as exc:
            raise ParseError(f"第 {i} 页解析失败: {p.name} ({type(exc).__name__})") from exc
        # 空页也留块：位置要占住，否则后面页的 page_no 会整体前移一位
        blocks.append(Block(text=text, kind="page", page_no=i))
    return blocks


def parse_pdf(path: str | Path) -> str:
    """抽出 PDF 的文本层，按页序拼接，页间空一行。

    不做 OCR：扫描件会返回空字符串，这是已知限制，不在这里猜（见 NOTES）。
    页间用 `\\n\\n` 而不是 `\\n`，是因为切片时要能按页边界下刀，
    后面 `chunks.page_no` 就是靠这个还原出来的。
    """
    return render_text(_pdf_blocks(Path(path)))


# ---------------------------------------------------------------- Word

def _iter_body_blocks(document: Document) -> Iterator[Paragraph | Table]:
    """按文档里的真实顺序吐出段落和表格。

    为什么不用 `document.paragraphs`：那个属性只收集 `<w:p>`，表格整张消失。
    企业文档里表格常常才是重点（指标、参数、报价），丢表格等于丢正文。
    这里直接走 body 的 XML 子节点，`<w:p>` 和 `<w:tbl>` 谁在前谁先出。
    `<w:sectPr>` 这类节属性节点被跳过，它们没有可读文本。
    """
    for child in document.element.body.iterchildren():
        if child.tag == f"{_W}p":
            yield Paragraph(child, document)
        elif child.tag == f"{_W}tbl":
            yield Table(child, document)


def _table_to_text(table: Table) -> str:
    """一张表转成多行文本，单元格之间用 ` | `。

    选 ` | ` 不选制表符：文本最终要进日志、进切片预览，制表符在那里看不见，
    而竖线在纯文本里是分隔符的通行写法，人一眼能看懂这是表格。
    单元格内的换行压成空格，保证"一行表格文本 = 一行源表格"。
    """
    rows: list[str] = []
    for row in table.rows:
        cells = [" ".join(cell.text.split()) for cell in row.cells]
        last = max((i for i, cell in enumerate(cells) if cell), default=-1)
        if last >= 0:  # 整行空白的行不要，Word 里常拿它当间距
            # 只切到最后一个非空单元格，避免 "甲 | " 这种尾随分隔符,
            # 也不用 rstrip 硬切——那会连内容里自带的竖线一起吃掉
            rows.append(" | ".join(cells[: last + 1]))
    return "\n".join(rows)


def _docx_blocks(p: Path) -> list[Block]:
    if not p.is_file():
        raise ParseError(f"文件不存在: {p}")

    try:
        document = Document(str(p))
    except Exception as exc:  # 不是 zip / 不是 OOXML / 加密，全在这里
        raise ParseError(f"不是可读的 .docx: {p.name} ({type(exc).__name__})") from exc

    blocks: list[Block] = []
    for item in _iter_body_blocks(document):
        if isinstance(item, Paragraph):
            text, kind = item.text.strip(), "paragraph"
        else:
            text, kind = _table_to_text(item), "table"
        if text:
            blocks.append(Block(text=text, kind=kind))
    return blocks


def parse_docx(path: str | Path) -> str:
    """抽出 Word 正文：段落一段一块，表格一张一块，块间空一行。

    和 PDF 对齐的是"块"这个概念而不是"页"：PDF 一块 = 一页，Word 一块 = 一段
    或一张表。下游切片器只认"块"这个单位，两种来源就能走同一条路。

    Word 没有真实页码——分页是渲染时按纸张宽度算出来的，文件里不存。
    所以 docx 的 `chunks.page_no` 一律为空，这不是缺陷，是格式本身如此。
    """
    return render_text(_docx_blocks(Path(path)))


# ---------------------------------------------------------------- Excel

def _cell_text(value: object) -> str:
    """单元格值转文本。空白返回空串，整数别带 .0。"""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        # openpyxl 把整数也读成 float，4800 会变成 "4800.0"，检索时对不上
        return str(int(value))
    if isinstance(value, datetime) and value.time() == dtime(0, 0):
        # 日期在 Excel 里是带时间的，整数日期显示成 "2026-12-09" 才像人写的
        return value.date().isoformat()
    # 单元格内换行会破坏"一行表格 = 一行文本"，压成空格
    return " ".join(str(value).split())


def _merged_anchors(ws: Worksheet) -> dict[tuple[int, int], tuple[int, int]]:
    """合并区域里每个格子都指向左上角的坐标。

    不铺平会出这个现象：表头 A1:C1 合并写着"材料参数"，读出来是
    `材料参数 | None | None`，后面每一列的含义全丢了。企业 Excel 的表头
    大量合并，这一条不做，抽出来的表就只剩第一列有意义。
    """
    anchors: dict[tuple[int, int], tuple[int, int]] = {}
    for rng in ws.merged_cells.ranges:
        for row in range(rng.min_row, rng.max_row + 1):
            for col in range(rng.min_col, rng.max_col + 1):
                anchors[(row, col)] = (rng.min_row, rng.min_col)
    return anchors


def _resolved_value(
    ws_value: Worksheet,
    ws_formula: Worksheet,
    row: int,
    col: int,
    anchors: dict[tuple[int, int], tuple[int, int]],
) -> object:
    """取一格的值：算出过的值优先，没算过就给公式原文。

    为什么要开两遍文件：openpyxl 的 `data_only` 是打开时决定的，一个
    workbook 里看不到"公式"和"缓存值"两样。只读值的话，程序生成、从没在
    Excel 里打开过的工作簿读出来全是空——而且不是整本空，是有标题行、
    公式列全消失，最难看的那种。
    """
    src = anchors.get((row, col), (row, col))
    value = ws_value.cell(row=src[0], column=src[1]).value
    if value is not None:
        return value
    formula = ws_formula.cell(row=src[0], column=src[1]).value
    return formula if isinstance(formula, str) and formula.startswith("=") else None


def _sheet_to_text(ws_value: Worksheet, ws_formula: Worksheet) -> str:
    """一张工作表转成多行文本，一行源表 = 一行文本，单元格间 ` | `。

    和 Word 的表格用同一个分隔符和同一种"一行一条"的形状，这样下游看到
    `a | b | c` 就知道是表格行，不用问它来自哪种文件。
    """
    anchors = _merged_anchors(ws_value)
    lines: list[str] = []
    for row in ws_value.iter_rows():
        cells = [
            _cell_text(_resolved_value(ws_value, ws_formula, c.row, c.column, anchors))
            for c in row
        ]
        nonempty = [text for text in cells if text]
        if len(nonempty) > 1 and len(set(nonempty)) == 1:
            # 整行都是同一个值 = 一条横跨全表的合并标题。铺平后它会出现
            # N 遍（真实文件里见过 5 遍），对检索是纯噪音，还白占字数预算。
            cells = [nonempty[0]]
        last = max((i for i, text in enumerate(cells) if text), default=-1)
        if last >= 0:  # 整行空白不要；尾部空列切掉，别留一串竖线
            lines.append(" | ".join(cells[: last + 1]))
    return "\n".join(lines)


def _xlsx_blocks(p: Path) -> list[Block]:
    """一本工作簿的块列表，一个非空 sheet 一块。

    sheet 名留在 `Block.sheet` 里：企业 Excel 常年是多页的（汇总/明细/参数），
    切片里不知道出处就没法回答"这个数在哪张表里"。
    """
    if not p.is_file():
        raise ParseError(f"文件不存在: {p}")

    try:
        wb_values = load_workbook(str(p), data_only=True)
    except Exception as exc:  # 不是 zip / 不是 OOXML / 加密，全在这里
        raise ParseError(f"不是可读的 .xlsx: {p.name} ({type(exc).__name__})") from exc

    try:
        try:
            wb_formulas = load_workbook(str(p), data_only=False)
        except Exception as exc:
            raise ParseError(f"不是可读的 .xlsx: {p.name} ({type(exc).__name__})") from exc
        try:
            blocks: list[Block] = []
            for ws_value, ws_formula in zip(wb_values.worksheets, wb_formulas.worksheets):
                text = _sheet_to_text(ws_value, ws_formula)
                if text:
                    blocks.append(Block(text=text, kind="sheet", sheet=ws_value.title))
            return blocks
        finally:
            wb_formulas.close()
    finally:
        wb_values.close()


def parse_xlsx(path: str | Path) -> str:
    """抽出工作簿的单元格文本：一个 sheet 一块，块间空一行。

    检索要的是"钢筋单价 4800"，不是"=VLOOKUP(...)"，所以算出过的值优先；
    只有值缺失的那一格才退到公式原文。取值顺序在 `_resolved_value` 里。
    """
    return render_text(_xlsx_blocks(Path(path)))


# ---------------------------------------------------------------- 纯文本

_TEXT_ENCODINGS = ("utf-8-sig", "gb18030")


def _text_blocks(p: Path) -> list[Block]:
    """纯文本 / markdown：空行分段，一段一块。

    gb18030 兜底是因为 Windows 上的记事本和很多导出脚本默认还是 GBK；
    utf-8-sig 先试是因为 Excel 导出的 csv/txt 常带 BOM。
    """
    if not p.is_file():
        raise ParseError(f"文件不存在: {p}")

    raw = p.read_bytes()
    for encoding in _TEXT_ENCODINGS:
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:  # pragma: no cover - 两种编码都解不开的概率极低
        raise ParseError(f"认不出文本编码: {p.name}")

    # Windows 上 write_text 会把 \n 写成 \r\n；统一成 \n 再分段
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    blocks: list[Block] = []
    for piece in re.split(r"\n[ \t]*\n", text):
        body = piece.strip()
        if body:
            blocks.append(Block(text=body, kind="paragraph"))
    return blocks


# ---------------------------------------------------------------- 分派

_BLOCKERS: dict[str, Callable[[Path], list[Block]]] = {
    ".pdf": _pdf_blocks,
    ".docx": _docx_blocks,
    ".xlsx": _xlsx_blocks,
    ".txt": _text_blocks,
    ".md": _text_blocks,
}

# 给 CLI 和上传链用的公开清单：哪些扩展名能进来
SUPPORTED_SUFFIXES = frozenset(_BLOCKERS)


def _unsupported(p: Path) -> ParseError:
    suffix = p.suffix.lower()
    hint = ""
    if suffix == ".doc":
        hint = "；老 .doc 格式先在 Word 里另存为 .docx"
    elif suffix == ".xls":
        hint = "；老 .xls 格式先另存为 .xlsx"
    return ParseError(f"不支持的格式: {suffix or '(无扩展名)'}（{p.name}）{hint}")


def parse_blocks(path: str | Path) -> list[Block]:
    """按扩展名分派，返回带结构的块列表。切片器从这里进。"""
    p = Path(path)
    blocker = _BLOCKERS.get(p.suffix.lower())
    if blocker is None:
        raise _unsupported(p)
    return blocker(p)


def parse(path: str | Path) -> str:
    """整份文件的纯文本。上传链落库预览、日志、老调用方都走这里。"""
    return render_text(parse_blocks(path))
