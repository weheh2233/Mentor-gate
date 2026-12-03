"""本地解析器：txt / md -> ParsedDocument。

这两类文件本身就有文字，不需要 MinerU；只要把内容变成 ParsedBlock，
后续 chunk_document 就能和 PDF/docx/pptx 走同一套父子块切分。
"""

import re

from app.rag.parser.base import ParsedBlock, ParsedDocument

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")


def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def parse_text(filename: str, data: bytes) -> ParsedDocument:
    """纯文本：按空行分段，每段一个 text block。"""
    text = _normalize_newlines(data.decode("utf-8", errors="ignore"))

    blocks: list[ParsedBlock] = []
    for section in re.split(r"\n\s*\n", text):
        content = section.strip()
        if content:
            blocks.append(ParsedBlock(type="text", text=content, page=1))

    return ParsedDocument(
        blocks=blocks,
        page_count=1,
        parser="local",
        parser_version="1",
    )


def parse_markdown(filename: str, data: bytes) -> ParsedDocument:
    """Markdown：按 # 标题和空行切出 heading / text 块。

    heading_path 不在这里填，交给 chunk_document 的标题栈统一处理。
    """
    text = _normalize_newlines(data.decode("utf-8-sig", errors="replace"))

    blocks: list[ParsedBlock] = []
    paragraph: list[str] = []

    def flush_paragraph() -> None:
        content = "\n".join(paragraph).strip()
        if content:
            blocks.append(ParsedBlock(type="text", text=content, page=1))
        paragraph.clear()

    for line in text.splitlines():
        match = _HEADING_RE.match(line)
        if match:
            # 标题出现前，先把累积的段落落盘
            flush_paragraph()
            blocks.append(
                ParsedBlock(
                    type="heading",
                    text=match.group(2).strip(),
                    page=1,
                    level=len(match.group(1)),
                )
            )
        elif not line.strip():
            # 空行是段落边界
            flush_paragraph()
        else:
            paragraph.append(line.rstrip())

    flush_paragraph()

    return ParsedDocument(
        blocks=blocks,
        page_count=1,
        parser="local",
        parser_version="1",
    )