"""切片层：把解析出来的块拼成检索单元（W3 的 D4 定的第一版）。

策略：
- 目标 600 字/片，上限 900。600 是中文段落"能独立讲清一件事"的量级，
  也给后面 512 token 的上下文窗口留出余量。上限比目标高，是因为
  "一整段话"比"刚好 600 字"更值钱：为了凑整把段落切开，检索出来是半截话。
- 相邻片重叠 80 字。横跨切点的那句话在两片里都能读到，命中后不至于是半句。
- 页是硬边界。PDF 一页再短也单独成片，不和下一页拼：`chunks.page_no` 一片
  只能记一个页码，拼了就只能指错页。宁可片小一点。
- 表格按行切，每片重复表头；Excel 每片再带 `[sheet: 名]`。第 200 行单独
  读出来是 `钢筋 | 8 | 4100`，没有表头就是天书。
- Word 段落这类小片可以自由合并到目标长度，因为它们的边界没有语义。

不做的：按标题层级切（解析层还没保留样式）、按语义相似度切（要先有
embedding，那是 W4 的事）、OCR（扫描件在解析层就是空文本）。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from parsers import Block, parse_blocks

TARGET_CHARS = 600
MAX_CHARS = 900
OVERLAP_CHARS = 80
MIN_TAIL_CHARS = 120

# 句子结束符。换行也算：段尾本来就是天然的切点
_SENTENCE_ENDS = "。！？；.!?;\n"


@dataclass(frozen=True)
class Chunk:
    """一个检索单元。字段名与 `chunks` 表一一对应，`as_dict()` 直接进库。"""

    chunk_index: int
    content: str
    char_count: int
    page_no: int | None = None

    def as_dict(self) -> dict:
        return {
            "chunk_index": self.chunk_index,
            "content": self.content,
            "char_count": self.char_count,
            "page_no": self.page_no,
        }


def chunk_blocks(
    blocks: list[Block],
    *,
    target: int = TARGET_CHARS,
    max_chars: int = MAX_CHARS,
    overlap: int = OVERLAP_CHARS,
) -> list[Chunk]:
    """块列表 → 切片列表，顺序与块一致，`chunk_index` 从 0 连续编号。

    分两步：先把块拆成"单元"（一个段落、一页里的一个片、一张表切出的一片），
    再把单元按顺序装进目标长度的切片。单元本身不再切，所以切点永远落在
    段落/表格行/页内的句子边界上，不会切出半句话。
    """
    if not 0 <= overlap < target < max_chars:
        raise ValueError("切片参数必须满足 0 <= overlap < target < max_chars")

    # (文本, 页码, 段落组号)。段落组号用来判断"新片该不该带上一片的尾巴"：
    # 只有同一组连续段落被拆到两片时才需要重叠，页内和表内重叠由拆分函数自己做。
    units: list[tuple[str, int | None, int | None]] = []
    pending: list[str] = []
    run_id = 0

    def emit_pending() -> None:
        nonlocal run_id
        if not pending:
            return
        for paragraph in pending:
            if len(paragraph) <= max_chars:
                units.append((paragraph, None, run_id))
            else:
                # 单段就超上限：段落边界救不了，按句号切，页内重叠在 _split_text 里
                units.extend(
                    (piece, None, None)
                    for piece in _split_text(
                        paragraph, target=target, max_chars=max_chars, overlap=overlap
                    )
                )
        pending.clear()
        run_id += 1

    for block in blocks:
        text = block.text.strip()
        if not text:
            continue

        if block.kind == "paragraph":
            pending.append(text)
            continue

        emit_pending()

        if block.kind == "page":
            units.extend(
                (piece, block.page_no, None)
                for piece in _split_text(text, target=target, max_chars=max_chars, overlap=overlap)
            )
        elif block.kind == "table":
            units.extend(
                (piece, None, None) for piece in _chunk_table(text, target=target)
            )
        elif block.kind == "sheet":
            prefix = f"[sheet: {block.sheet}]\n" if block.sheet else ""
            units.extend(
                (prefix + piece, None, None) for piece in _chunk_table(text, target=target)
            )
        else:
            raise ValueError(f"未知的块类型: {block.kind!r}")

    emit_pending()

    chunks: list[Chunk] = []
    current = ""
    current_page: int | None = None
    current_run: int | None = None
    last_flush_run: int | None = None
    last_flush_content = ""

    def flush() -> None:
        nonlocal current, current_page, current_run, last_flush_run, last_flush_content
        if not current:
            return
        chunks.append(Chunk(len(chunks), current, len(current), current_page))
        last_flush_content, last_flush_run = current, current_run
        current, current_page, current_run = "", None, None

    for text, page_no, unit_run in units:
        # 页是硬边界：一页的文字不与下一页拼，page_no 才指得准
        if current and page_no != current_page:
            flush()

        if current:
            candidate = f"{current}\n\n{text}"
            if len(candidate) > max_chars:
                flush()
                candidate = text
                # 同一组连续段落被拆开时，新片带上一片的尾巴
                if unit_run is not None and unit_run == last_flush_run:
                    seed = _tail_overlap(last_flush_content, overlap)
                    if seed and len(seed) + 2 + len(text) <= max_chars:
                        candidate = f"{seed}\n\n{text}"
        else:
            candidate = text

        if not current:
            current_page = page_no
        current_run = unit_run
        current = candidate

    flush()
    return chunks


def _tail_overlap(text: str, overlap: int) -> str:
    """取一段文字的尾巴当下一片的开头，首尾空白去掉。"""
    if overlap <= 0 or not text:
        return ""
    return text[-overlap:].strip()



def chunk_file(path: str | Path) -> list[Chunk]:
    """便捷入口：文件 → 解析 → 切片。手工验真实文件用（scripts/parse.py --chunks）。"""
    return chunk_blocks(parse_blocks(path))


def _soft_cut(text: str, start: int, limit: int) -> int:
    """在 (start, limit] 里找最后一个句子结尾；找不到就切在 limit。

    只从后半段开始找：切点太靠前会切出大量半片，检索时上下文不够。
    """
    lower = start + max((limit - start) // 2, 1)
    for i in range(limit - 1, lower - 1, -1):
        if text[i] in _SENTENCE_ENDS:
            return i + 1
    return limit


def _split_text(text: str, *, target: int, max_chars: int, overlap: int) -> list[str]:
    """一段连续文本切成若干片，片间重叠 `overlap` 个字符。"""
    text = text.strip()
    if not text:
        return []
    if len(text) <= max_chars:
        return [text]

    pieces: list[str] = []
    start = 0
    n = len(text)
    while start < n:
        if n - start <= max_chars:
            end = n
        else:
            end = _soft_cut(text, start, min(start + target, n))
            if end <= start:  # pragma: no cover - 防御：空转时硬切
                end = min(start + max_chars, n)
            # 尾巴太短就并进这一片：20 字的残片检索时只会占 top-k 名额
            if n - end < MIN_TAIL_CHARS and n - start <= max_chars:
                end = n

        piece = text[start:end].strip()
        if piece:
            pieces.append(piece)
        if end >= n:
            break

        start = end - overlap
        while start < n and text[start].isspace():
            start += 1
    return pieces


def _header_len(lines: list[str]) -> int:
    """表头占前几行：从第一行起，到第一条 `a | b | c` 表格行为止。

    常见两种形态：首行就是列名（一行）；首行是跨列大标题、第二行才是列名
    （两行）。标题占更多行、或者整张表没有表头，这里分不出来，会按"首行当
    表头"处理（已知限制，见 NOTES）。
    """
    for i, line in enumerate(lines):
        if " | " in line:
            return i + 1
    return 1


def _chunk_table(text: str, *, target: int) -> list[str]:
    """表格：按行切成 `表头 + 若干行`，每片都带表头。"""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return []

    header_len = _header_len(lines)
    header = "\n".join(lines[:header_len])
    rows = lines[header_len:]
    if not rows:
        return [header]

    pieces: list[str] = []
    current: list[str] = []
    size = len(header)
    for row in rows:
        if current and size + 1 + len(row) > target:
            pieces.append("\n".join([header, *current]))
            current, size = [], len(header)
        current.append(row)
        size += 1 + len(row)
    if current:
        pieces.append("\n".join([header, *current]))
    return pieces
