"""本地 txt/md 解析器单测：纯函数，不连数据库。"""

from app.rag.chunker import chunk_document
from app.rag.parser.local import parse_markdown, parse_text


def test_text_split_by_blank_lines():
    data = "第一段内容。\n\n第二段内容。\n\n\n   \n".encode("utf-8")
    document = parse_text("note.txt", data)

    assert [block.text for block in document.blocks] == [
        "第一段内容。",
        "第二段内容。",
    ]
    assert all(block.type == "text" and block.page == 1 for block in document.blocks)
    assert document.page_count == 1
    assert document.parser == "local"


def test_markdown_headings_and_paragraphs():
    data = (
        "# 培训手册\n"
        "\n"
        "开篇说明。\n"
        "\n"
        "## 2.3 数据库\n"
        "第一段。\n"
        "第二行。\n"
        "\n"
        "### 2.3.1 连接字符串\n"
        "连接字符串格式。\n"
    ).encode("utf-8")
    document = parse_markdown("manual.md", data)

    assert [(b.type, b.text, b.level) for b in document.blocks] == [
        ("heading", "培训手册", 1),
        ("text", "开篇说明。", None),
        ("heading", "2.3 数据库", 2),
        ("text", "第一段。\n第二行。", None),
        ("heading", "2.3.1 连接字符串", 3),
        ("text", "连接字符串格式。", None),
    ]


def test_markdown_feeds_into_chunker():
    """本地解析结果和 PDF 一样能进同一套父子块切分。"""
    data = (
        "# 培训手册\n"
        "## 2.3 数据库\n"
        "连接字符串 timeout=30s。\n"
        "## 2.4 连接池\n"
        "pool_size 默认 10。\n"
    ).encode("utf-8")
    result = chunk_document(parse_markdown("manual.md", data))

    assert [parent.heading_path for parent in result.parents] == [
        ["培训手册", "2.3 数据库"],
        ["培训手册", "2.4 连接池"],
    ]
    assert all(child.parent_index is not None for child in result.children)