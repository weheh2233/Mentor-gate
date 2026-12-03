"""父子块切分单测：纯函数，不连数据库。"""

import pytest

from app.rag.chunker import ChunkingConfig, build_heading_paths, chunk_document
from app.rag.parser.base import ParsedBlock, ParsedDocument


def _doc(blocks: list[ParsedBlock]) -> ParsedDocument:
    return ParsedDocument(
        blocks=blocks,
        page_count=max(block.page for block in blocks) if blocks else 0,
        parser="test",
        parser_version="0",
    )


def _h(text: str, level: int, page: int = 1) -> ParsedBlock:
    return ParsedBlock(type="heading", text=text, page=page, level=level)


def _t(text: str, page: int = 1) -> ParsedBlock:
    return ParsedBlock(type="text", text=text, page=page)


# --- 标题栈 ---

def test_heading_path_allows_level_jump():
    blocks = [_h("第1章", 1), _h("1.2.1 小节", 3), _t("正文")]
    paths = build_heading_paths(blocks)

    assert paths[1].heading_path == ["第1章", "1.2.1 小节"]
    assert paths[2].heading_path == ["第1章", "1.2.1 小节"]


def test_heading_path_pops_same_level():
    blocks = [_h("第1章", 1), _h("2.1 甲", 2), _h("2.2 乙", 2), _t("正文")]
    paths = build_heading_paths(blocks)

    # 同级标题到达时，上一个同级标题必须出栈
    assert paths[3].heading_path == ["第1章", "2.2 乙"]


def test_no_heading_means_empty_path():
    paths = build_heading_paths([_t("纯文本一"), _t("纯文本二")])
    assert all(block.heading_path == [] for block in paths)


# --- 父块 ---

def test_parent_split_at_parent_level():
    blocks = [
        _h("第1章", 1),
        _h("1.1 节", 3), _t("甲段正文"),
        _h("1.2 节", 3), _t("乙段正文"),
    ]
    result = chunk_document(_doc(blocks))

    assert [p.heading_path for p in result.parents] == [
        ["第1章", "1.1 节"],
        ["第1章", "1.2 节"],
    ]
    # 空父块（只有标题没正文）不应入库
    assert all(p.content.strip() for p in result.parents)


def test_parent_does_not_cross_chapter():
    blocks = [
        _h("第1章", 1), _h("1.1", 3), _t("第一章正文"),
        _h("第2章", 1), _h("2.1", 3), _t("第二章正文"),
    ]
    result = chunk_document(_doc(blocks))

    for parent in result.parents:
        assert not ("第一章正文" in parent.content and "第二章正文" in parent.content)


def test_oversized_parent_is_split():
    long_text = "这是一句用来撑大父块的正文。" * 800
    blocks = [_h("1.1 超长节", 3), _t(long_text)]
    result = chunk_document(_doc(blocks), ChunkingConfig(max_parent_tokens=300))

    assert len(result.parents) >= 2
    # 拆分允许在句子边界轻微超限，但不该失控
    assert all(p.token_count <= 300 * 1.5 for p in result.parents)


# --- 子块 ---

def test_children_point_to_parent_and_offsets_match():
    text = "。".join(f"第{i}句" for i in range(400)) + "。"
    blocks = [_h("1.1 节", 3), _t(text)]
    result = chunk_document(_doc(blocks))

    assert result.children
    for child in result.children:
        assert child.parent_index is not None
        parent = result.parents[child.parent_index]
        start, end = child.parent_offset
        assert parent.content[start:end] == child.content


def test_children_do_not_cross_pages():
    page1 = "第一页的正文句子。" * 200
    page2 = "第二页的正文句子。" * 200
    blocks = [_h("1.1 节", 3), _t(page1, page=1), _t(page2, page=2)]
    result = chunk_document(_doc(blocks))

    assert result.children
    assert {child.page for child in result.children} == {1, 2}
    # 子块不跨页：起始页必须等于结束页
    assert all(child.page == child.page_end for child in result.children)


def test_small_table_kept_in_one_child():
    table_text = "| 参数 | 默认值 |\n|---|---|\n" + "\n".join(
        f"| p{i} | v{i} |" for i in range(20)
    )
    blocks = [
        _h("1.1 配置表", 3),
        ParsedBlock(type="table", text=table_text, page=1, meta={"table": True}),
    ]
    result = chunk_document(_doc(blocks))

    # 未超过 2 * child_tokens 的表格应整块落在一个子块里
    assert any(table_text in child.content for child in result.children)


def test_table_child_carries_table_meta():
    """表格的 rows/cols/cross_page 要从 ParsedBlock.meta 传到子块。"""
    table_text = "| 参数 | 默认值 |\n| --- | --- |\n| timeout | 30s |"
    table_meta = {"table": True, "rows": 1, "cols": 2, "cross_page": True}
    blocks = [
        _h("1.1 配置表", 3),
        ParsedBlock(type="table", text=table_text, page=1, meta=table_meta),
    ]
    result = chunk_document(_doc(blocks))

    table_child = next(child for child in result.children if table_text in child.content)
    assert table_child.meta == table_meta


def test_large_table_not_split_by_sentences():
    """超过 max_parent_tokens 的表格也必须整块保留（设计文档 4.7：不切断行）。"""
    table_text = "| 参数 | 默认值 |\n|---|---|\n" + "\n".join(
        f"| p{i} | v{i} |" for i in range(400)
    )
    blocks = [
        _h("1.1 大表", 3),
        ParsedBlock(type="table", text=table_text, page=1, meta={"table": True}),
    ]
    result = chunk_document(_doc(blocks))

    # 表格文本必须完整出现在某一个子块里，不能按行/句拆开
    assert any(table_text in child.content for child in result.children)


def test_adjacent_children_overlap():
    text = "这是一句用于测试重叠的完整句子。" * 120
    blocks = [_h("1.1 节", 3), _t(text)]
    result = chunk_document(_doc(blocks))

    children = result.children
    assert len(children) >= 2
    first, second = children[0], children[1]

    # 第二个子块应以第一个子块的某段后缀开头（重叠对齐到句子边界）
    has_overlap = any(
        first.content.endswith(second.content[:k])
        for k in range(min(len(second.content), 300), 0, -1)
    )
    assert has_overlap, "相邻子块之间应有 child_overlap 重叠"