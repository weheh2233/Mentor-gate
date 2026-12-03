"""MinerU 归一化单测：纯函数，不连 mineru-api。

用一份最小 middle_json 覆盖排序、页码、类型映射、公式拼接、bbox 透传。
实现完成后请删除 pytestmark。
"""

import pytest

from app.rag.parser.mineru import normalize_blocks



def _middle_json() -> dict:
    """模拟 docvortex.middle v2.0 的最小结构（页序故意打乱）。"""
    return {
        # 真实返回里这两个字段用于校验格式和取解析器版本
        "schema": "docvortex.middle",
        "schema_version": "2.0",
        "metadata": {
            "producer": {"name": "mineru", "version": "4.2.3"},
            "document": {"page_count": 2},
        },
        "pages": [
            {
                "page_idx": 1,
                "blocks": [
                    {
                        "type": "text",
                        "index": 0,
                        "bbox": [0.1, 0.2, 0.9, 0.4],
                        "content": [{"type": "text", "content": "第二页正文"}],
                    }
                ],
            },
            {
                "page_idx": 0,
                "blocks": [
                    {
                        "type": "doc_title",
                        "index": 0,
                        "bbox": [0.1, 0.1, 0.9, 0.2],
                        "level": 1,
                        "content": [{"type": "text", "content": "培训手册"}],
                    },
                    {
                        "type": "paragraph_title",
                        "index": 1,
                        "bbox": [0.1, 0.3, 0.9, 0.35],
                        "level": 2,
                        "content": [{"type": "text", "content": "2.3 数据库"}],
                    },
                    {
                        "type": "text",
                        "index": 2,
                        "bbox": [0.1, 0.4, 0.9, 0.5],
                        "content": [
                            {"type": "text", "content": "极限 "},
                            {"type": "equation_inline", "content": "\\lim_{x \\to 0}"},
                            {"type": "text", "content": " 等于 0"},
                        ],
                    },
                ],
            },
        ],
    }


def test_blocks_are_in_reading_order():
    document = normalize_blocks(_middle_json())

    assert document.blocks[0].text == "培训手册"
    assert document.blocks[-1].text == "第二页正文"


def test_page_is_one_based():
    document = normalize_blocks(_middle_json())

    assert document.blocks[0].page == 1
    assert document.blocks[-1].page == 2


def test_heading_types_and_levels_mapped():
    document = normalize_blocks(_middle_json())

    title, section = document.blocks[0], document.blocks[1]
    assert title.type == "heading" and title.level == 1
    assert section.type == "heading" and section.level == 2


def test_inline_equation_wrapped_in_dollars():
    document = normalize_blocks(_middle_json())

    text = document.blocks[2].text
    assert "$\\lim_{x \\to 0}$" in text
    assert "极限" in text and "等于 0" in text


def test_bbox_passed_through():
    document = normalize_blocks(_middle_json())
    assert document.blocks[0].bbox == [0.1, 0.1, 0.9, 0.2]


def _middle_with_table() -> dict:
    """middle_json 里表格是 table_body span，content 是 HTML。"""
    return {
        "schema": "docvortex.middle",
        "schema_version": "2.0",
        "metadata": {
            "producer": {"name": "mineru", "version": "4.2.3"},
            "document": {"page_count": 1},
        },
        "pages": [{
            "page_idx": 0,
            "blocks": [{
                "type": "table",
                "index": 0,
                "bbox": [0.1, 0.1, 0.9, 0.3],
                "content": [{
                    "type": "table_body",
                    "index": 0,
                    "content": "<table><tr><td>参数</td></tr></table>",
                }],
            }],
        }],
    }


def _structured_with_table() -> dict:
    """structured_content 里同一张表已经是 Markdown，还带 caption。"""
    return {
        "pages": [{
            "page_idx": 0,
            "blocks": [{
                "type": "table",
                "bbox": [0.1, 0.1, 0.9, 0.3],
                "content": (
                    "| 参数 | 默认值 |\n| --- | --- |\n"
                    "| timeout | 30s |\n| pool_size | 10 |"
                ),
                "captions": ["表1 配置项"],
                "continues_prev": True,
            }],
        }],
    }


def test_table_uses_structured_markdown_and_meta():
    document = normalize_blocks(_middle_with_table(), _structured_with_table())
    block = document.blocks[0]

    assert block.type == "table"
    assert "表1 配置项" in block.text          # caption 跟表格同块
    assert "| timeout | 30s |" in block.text   # 表体是 Markdown
    assert block.meta["table"] is True
    assert block.meta["cols"] == 2
    assert block.meta["rows"] == 2             # 两行正文，不含表头/分隔行
    assert block.meta["cross_page"] is True    # continues_prev -> 跨页标记


def test_nested_span_content_is_flattened():
    """pptx 的 list 块 content 里还有一层 span 列表，必须递归拼平。"""
    middle = {
        "schema": "docvortex.middle",
        "schema_version": "2.0",
        "metadata": {"producer": {"version": "4.2.3"}, "document": {"page_count": 1}},
        "pages": [{
            "page_idx": 0,
            "blocks": [{
                "type": "list",
                "index": 0,
                "content": [{
                    "type": "text",
                    "content": [
                        {"type": "text", "content": "- item one"},
                        {"type": "text", "content": "- item two"},
                    ],
                }],
            }],
        }],
    }

    document = normalize_blocks(middle)
    assert document.blocks[0].text == "- item one- item two"
    assert document.blocks[0].type == "text"   # list 未在映射表里，按正文处理


def test_table_not_dropped_without_structured():
    """ structured_content 缺失时，表格 HTML 也必须保留，不能静默丢块。"""
    document = normalize_blocks(_middle_with_table())
    block = document.blocks[0]

    assert block.type == "table"
    assert "<table>" in block.text
    assert block.meta["table"] is True


def test_rejects_unknown_schema():
    """旧版 middle.json（pdf_info 结构）必须被拦住，不能静默产出空文档。"""
    payload = _middle_json()
    payload["schema"] = "mineru.middle.legacy"

    with pytest.raises(ValueError, match="schema"):
        normalize_blocks(payload)


def test_metadata_carried_over():
    document = normalize_blocks(_middle_json())

    assert document.page_count == 2
    assert document.parser == "mineru"
    # 版本号取 metadata.producer.version，不是 schema_version
    assert document.parser_version == "4.2.3"