"""切片层单测：目标长度、重叠、页边界、表头重复、编号连续。

样本都是内存里的 `Block`，不碰磁盘也不碰数据库——切片策略是纯函数，
不该为了测它去造三种文件。真文件走 `scripts/parse.py --chunks` 手工验。
"""
from __future__ import annotations

import pytest

from chunk import MAX_CHARS, chunk_blocks
from parsers import Block


def _paragraphs(*parts: str) -> list[Block]:
    return [Block(text=part, kind="paragraph") for part in parts]


def test_paragraphs_smaller_than_target_merge_into_one_chunk():
    """Word 一段一段切出来平均 52 字，直接入库检索时全是碎片。"""
    chunks = chunk_blocks(_paragraphs("甲" * 100, "乙" * 100), target=600, max_chars=900, overlap=80)
    assert len(chunks) == 1
    assert chunks[0].content == "甲" * 100 + "\n\n" + "乙" * 100
    assert chunks[0].char_count == len(chunks[0].content)
    assert chunks[0].page_no is None


def test_long_paragraph_run_splits_at_target_and_keeps_max():
    text = "句子。" * 400  # 1200 字，没有任何段落分隔
    chunks = chunk_blocks(_paragraphs(text), target=600, max_chars=900, overlap=80)
    assert len(chunks) >= 2
    assert all(chunk.char_count <= MAX_CHARS for chunk in chunks)
    assert all(chunk.content for chunk in chunks)


def test_adjacent_chunks_overlap_by_eighty_chars():
    """切点两侧的那句话必须两片都能读到，否则命中后是半句。"""
    text = "句子。" * 400
    chunks = chunk_blocks(_paragraphs(text), target=600, max_chars=900, overlap=80)
    assert chunks[0].content[-80:] == chunks[1].content[:80]


def test_page_is_a_hard_boundary_and_page_no_is_kept():
    """PDF 一页再短也不和下一页拼：拼了 page_no 只能指错其中一页。"""
    blocks = [Block(text="第1页" * 30, kind="page", page_no=1), Block(text="第2页" * 30, kind="page", page_no=2)]
    chunks = chunk_blocks(blocks, target=600, max_chars=900, overlap=80)
    assert [chunk.page_no for chunk in chunks] == [1, 2]
    assert chunks[0].content == "第1页" * 30
    assert chunks[1].content == "第2页" * 30


def test_long_page_splits_but_every_piece_keeps_the_page_number():
    page = "句子。" * 500  # 1500 字，超过单页上限
    chunks = chunk_blocks([Block(text=page, kind="page", page_no=7)], target=600, max_chars=900, overlap=80)
    assert len(chunks) >= 2
    assert all(chunk.page_no == 7 for chunk in chunks)
    assert all(chunk.char_count <= MAX_CHARS for chunk in chunks)


def test_empty_page_does_not_produce_a_chunk():
    """扫描件那一页是空的，它不该变成一片空文本。"""
    blocks = [Block(text="", kind="page", page_no=1), Block(text="有字", kind="page", page_no=2)]
    chunks = chunk_blocks(blocks)
    assert [(chunk.content, chunk.page_no) for chunk in chunks] == [("有字", 2)]


def test_word_table_repeats_header_in_every_piece():
    """第 200 行单独读出来是 `钢筋 | 8 | 4100`，没有表头就是天书。"""
    rows = "\n".join(f"钢筋{i} | {i} | {4000 + i}" for i in range(40))
    table = Block(text="材料 | 数量 | 单价\n" + rows, kind="table")
    chunks = chunk_blocks([table], target=100, max_chars=150, overlap=20)
    assert len(chunks) >= 2
    assert all(chunk.content.startswith("材料 | 数量 | 单价\n") for chunk in chunks)
    assert all(chunk.page_no is None for chunk in chunks)
    # 每行数据在整份切片里只出现一次：表格片之间不做行级重叠
    joined = "\n".join(chunk.content for chunk in chunks)
    assert joined.count("钢筋7 | 7 | 4007") == 1


def test_excel_sheet_pieces_carry_sheet_marker_and_header():
    """多页工作簿不知道出处，就答不出"这个数在哪张表里"。"""
    rows = "\n".join(f"规格{i} | {i}" for i in range(30))
    sheet = Block(text="材料 | 数量\n" + rows, kind="sheet", sheet="参数")
    chunks = chunk_blocks([sheet], target=120, max_chars=200, overlap=20)
    assert len(chunks) >= 2
    assert all(chunk.content.startswith("[sheet: 参数]\n材料 | 数量\n") for chunk in chunks)


def test_heading_paragraph_attaches_to_the_following_table():
    """真实文档是「小标题 → 一张表 → 小标题 → 一张表」。

    小标题单独成片，检索出来是 20 字的孤儿，什么也回答不了；跟着它的表走
    才有上下文。按块切分再按单元装片，就是为了让这种情况自动成立。
    """
    blocks = [
        Block(text="1.2 三层能力递进", kind="paragraph"),
        Block(text="阶段 | 产出\n① | 基础", kind="table"),
    ]
    chunks = chunk_blocks(blocks, target=600, max_chars=900, overlap=80)
    assert len(chunks) == 1
    assert chunks[0].content.startswith("1.2 三层能力递进")
    assert "阶段 | 产出" in chunks[0].content


def test_chunk_index_is_contiguous_from_zero():
    blocks = (
        _paragraphs("甲" * 200)
        + [Block(text="表头 | 值\n" + "\n".join(f"行{i} | {i}" for i in range(20)), kind="table")]
        + _paragraphs("乙" * 200)
    )
    chunks = chunk_blocks(blocks, target=100, max_chars=150, overlap=20)
    assert [chunk.chunk_index for chunk in chunks] == list(range(len(chunks)))
    assert all(chunk.char_count == len(chunk.content) for chunk in chunks)


def test_chunking_is_deterministic():
    """同一份输入切两遍结果一样，重切才敢用"先删后插"覆盖。"""
    blocks = _paragraphs("句子。" * 200, "另一段" * 100)
    assert chunk_blocks(blocks) == chunk_blocks(blocks)


def test_invalid_parameters_are_rejected():
    with pytest.raises(ValueError):
        chunk_blocks([], target=600, max_chars=600, overlap=80)  # target 必须小于 max
    with pytest.raises(ValueError):
        chunk_blocks([], target=600, max_chars=900, overlap=600)  # overlap 必须小于 target


def test_unknown_block_kind_is_rejected():
    """块类型是解析层与切片层的契约，多一种必须当场炸，不能默默丢掉内容。"""
    with pytest.raises(ValueError):
        chunk_blocks([Block(text="x", kind="heading")])
