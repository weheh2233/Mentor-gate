"""结构感知父子块切分。

输入 ParsedDocument（阅读顺序 + 标题层级 + 页码），输出 ChunkSet（父块 + 子块）。
算法细节以项目根目录 RAG父子块设计.md 第 2~4 节为准。

切分顺序：标题栈 -> 按 parent_level 分组 -> 父块按 token 上限打包 -> 在父块文本上切子块。
"""

from dataclasses import dataclass, field
import hashlib
import re
from typing import Literal

from app.rag.parser.base import ParsedBlock, ParsedDocument
from app.rag.tokens import count_tokens


@dataclass(slots=True)
class ChunkingConfig:
    """第一版参数，对应设计文档 7.1。"""

    parent_level: int = 3          # <= 该层级的标题开启新父块
    max_parent_tokens: int = 1500  # 父块上限，超长拆分
    child_tokens: int = 400        # 子块目标长度
    child_overlap: int = 50        # 子块尾部重叠
    min_child_tokens: int = 100    # 页末小块合并阈值（第一版可不做合并）


@dataclass(slots=True)
class Chunk:
    kind: Literal["parent", "child"]
    index: int                       # 同文档内按 kind 各自编号
    content: str
    heading_path: list[str]
    page: int                        # 1-based 起始页
    page_end: int                    # 结束页；子块不跨页时等于 page
    token_count: int
    content_hash: str
    bbox: list[float] | None = None
    parent_index: int | None = None       # 子块指回父块 index
    parent_offset: tuple[int, int] | None = None  # 子块在父块文本中的字符区间
    meta: dict = field(default_factory=dict)


@dataclass(slots=True)
class ChunkSet:
    """父块和子块分开返回：入库时先插父块拿 id，再用 index 映射回填子块。"""

    parents: list[Chunk]
    children: list[Chunk]


@dataclass(slots=True)
class _Unit:
    """父块内部的原子文本单元，切子块时靠它记录偏移和页码。"""

    text: str
    page: int
    bbox: list[float] | None
    type: str
    # 从 ParsedBlock.meta 带下来：表格的 rows/cols/cross_page 等，最终写到子块。
    meta: dict = field(default_factory=dict)


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _split_sentences(text: str) -> list[str]:
    """按中文句末标点和换行切句，保留标点。"""
    return [piece for piece in re.split(r"(?<=[。！？；\n])", text) if piece.strip()]


def _split_long_text(text: str, max_tokens: int) -> list[str]:
    """把超长文本按句子边界贪心打包；单句仍超限时按字符硬切。"""
    if count_tokens(text) <= max_tokens:
        return [text]

    pieces: list[str] = []
    buffer = ""#buffer是不断累积的最后接近maxtokens的str串，每一句往里面累计，
    # 最后再加一句就超了maxtoken的话，就不加那一句，先把当前的累积的一条buffer加到最终pieces里，
    # 再把buffer清空再放入那一句开始下一条的累计
    for sentence in _split_sentences(text):
        if count_tokens(sentence) > max_tokens:
            # 极端情况：一句话就超限，按估算比例硬切，避免产出无限大的块。
            # (1，step1),(step1,step2)。。。(step_n,end)最后一块无论多小都进piece（不过是根据比例确定的step，最后一块不会很极端的小）
            step = max(1, int(len(sentence) * max_tokens / max(1, count_tokens(sentence))))
            if buffer:
                pieces.append(buffer)
                buffer = ""
            pieces.extend(sentence[i:i + step] for i in range(0, len(sentence), step))
            continue
        if buffer and count_tokens(buffer + sentence) > max_tokens:
            pieces.append(buffer)
            buffer = sentence
        else:
            buffer += sentence
    if buffer:#for循环没有处理到的最后一点加到pieces里（能拿到但是最后一点没有走第二个count_token的if分支）
        pieces.append(buffer)
    return pieces or [text]


def build_heading_paths(blocks: list[ParsedBlock]) -> list[ParsedBlock]:
    """标题栈扫描，给每个 block 就地填 heading_path 并返回（设计文档 2.1）。"""
    stack: list[ParsedBlock] = []
    for block in blocks:
        if block.type == "heading":
            # level 缺失时按 1 处理，避免运行时 TypeError。
            level = block.level if block.level is not None else 1
            while stack:
                top_level = stack[-1].level if stack[-1].level is not None else 1
                if top_level < level:
                    break
                stack.pop()
            stack.append(block)
        block.heading_path = [h.text.strip() for h in stack]
    return blocks


def _group_blocks(
    blocks: list[ParsedBlock], config: ChunkingConfig
) -> list[dict]:
    """按 parent_level 分组：遇到该层级或更高级标题就开新组（设计文档 3.3）。"""
    groups: list[dict] = []
    current: dict | None = None
    for block in blocks:
        is_parent_heading = (
            block.type == "heading"
            and block.level is not None
            and block.level <= config.parent_level
        )
        if is_parent_heading or current is None:#开新组
            current = {"path": list(block.heading_path), "blocks": []}
            groups.append(current)
        #否则继续加block内容
        current["blocks"].append(block)
    return groups


def _pack_parent_units(
    units: list[_Unit], max_tokens: int
) -> list[list[_Unit]]:
    """按 token 上限把单元打包成父块；只有标题的 buffer 不急 flush。"""
    groups: list[list[_Unit]] = []
    buffer: list[_Unit] = []
    tokens = 0
    for unit in units:
        unit_tokens = count_tokens(unit.text)
        has_body = any(item.type != "heading" for item in buffer)
        if buffer and has_body and tokens + unit_tokens > max_tokens:
            groups.append(buffer)
            buffer = []
            tokens = 0
        buffer.append(unit)
        tokens += unit_tokens
    if buffer:
        groups.append(buffer)
    return groups


def _overlap_start(
    text: str, prev_start: int, prev_end: int, overlap_tokens: int
) -> int:
    """从上一个子块尾部回退约 overlap_tokens，并对齐到句子边界（设计文档 4.10）。"""
    cursor = prev_end
    while cursor > prev_start and count_tokens(text[cursor:prev_end]) < overlap_tokens:
        cursor -= 1
    match = re.search(r"[。！？；\n]", text[cursor:prev_end])
    return cursor + match.end() if match else cursor


def _append_child(
    parent: Chunk,
    parent_text: str,
    start: int,
    end: int,
    page: int,
    children: list[Chunk],
    meta: dict | None = None,
) -> None:
    if start is None or end is None or end <= start:
        return
    content = parent_text[start:end]
    children.append(
        Chunk(
            kind="child",
            index=len(children),
            content=content,
            heading_path=list(parent.heading_path),
            page=page,
            page_end=page,  # 子块不跨页：页边界处已强制 flush
            token_count=count_tokens(content),
            content_hash=_hash(content),
            bbox=parent.bbox,
            parent_index=parent.index,
            parent_offset=(start, end),
            meta=dict(meta or {}),
        )
    )


def _emit_children(
    parent: Chunk,
    units: list[_Unit],
    config: ChunkingConfig,
    children: list[Chunk],
) -> None:
    """在父块文本上切子块（设计文档第 4 节）。

    子块 content 一律用 parent_text[start:end] 切片，
    这样 parent_offset 天然满足 parent.content[start:end] == child.content。
    """
    # 先拼父块文本，并记录每个单元在文本里的字符区间。
    parts: list[str] = []
    spans: list[tuple[int, int, _Unit]] = []
    cursor = 0
    for unit in units:
        if parts:
            cursor += 1  # 单元之间的 "\n"
        parts.append(unit.text)
        spans.append((cursor, cursor + len(unit.text), unit))
        cursor += len(unit.text)
    parent_text = "\n".join(parts)

    start = end = None
    page = None
    child_meta: dict = {}

    for span_start, span_end, unit in spans:
        # 跨页：强制结束当前子块，新子块不继承 overlap。
        if start is not None and unit.page != page:
            _append_child(parent, parent_text, start, end, page, children, child_meta)
            start = end = None
            child_meta = {}

        unit_tokens = count_tokens(parent_text[span_start:span_end])

        # 表格/代码尽量整块：先结束当前子块，再单独成块，并带上块自己的 meta。
        if unit.type in ("table", "code") and unit_tokens <= 2 * config.child_tokens:
            if start is not None:
                _append_child(parent, parent_text, start, end, page, children, child_meta)
                start = end = None
                child_meta = {}
            _append_child(
                parent, parent_text, span_start, span_end, unit.page, children, unit.meta
            )
            continue

        # 当前子块放不下：先结束，再从上一个子块尾部取 overlap 作为新起点。
        if (
            start is not None
            and count_tokens(parent_text[start:end]) + unit_tokens > config.child_tokens
        ):
            previous = (start, end, page)
            _append_child(parent, parent_text, start, end, page, children, child_meta)
            child_meta = {}
            if unit.page == previous[2]:
                start = _overlap_start(
                    parent_text, previous[0], previous[1], config.child_overlap
                )
            else:
                start = span_start
            end = start

        if start is None:
            start = span_start
        end = span_end
        page = unit.page
        child_meta.update(unit.meta)

    if start is not None:
        _append_child(parent, parent_text, start, end, page, children, child_meta)


def chunk_document(
    document: ParsedDocument, config: ChunkingConfig | None = None
) -> ChunkSet:
    """解析结果 -> 父子块。"""
    config = config or ChunkingConfig()
    blocks = build_heading_paths(document.blocks)

    parents: list[Chunk] = []
    children: list[Chunk] = []

    for group in _group_blocks(blocks, config):
        group_blocks = group["blocks"]
        # 只有标题、没有正文的组直接丢弃（设计文档 2.4）。
        if not any(b.type != "heading" and b.text.strip() for b in group_blocks):
            continue

        # 先把 block 展开成单元。
        # 表格/代码整块保留：按句拆会把表头和行拆散，设计文档 4.7 要求不切断行。
        # 其他类型超长时按句子拆开，避免单个父块过大。
        units: list[_Unit] = []
        for block in group_blocks:
            if block.type in ("table", "code"):
                if block.text.strip():
                    units.append(
                        _Unit(
                            text=block.text,
                            page=block.page,
                            bbox=block.bbox,
                            type=block.type,
                            meta=dict(block.meta),
                        )
                    )
                continue
            for piece in _split_long_text(block.text, config.max_parent_tokens):
                if piece.strip():
                    units.append(
                        _Unit(
                            text=piece,
                            page=block.page,
                            bbox=block.bbox,
                            type=block.type,
                            meta=dict(block.meta),
                        )
                    )
        if not units:
            continue

        # 每个父块打包完，立刻在它的文本上切子块，保证 offset 对应本父块。
        for parent_units in _pack_parent_units(units, config.max_parent_tokens):
            content = "\n".join(unit.text for unit in parent_units)
            parent = Chunk(
                kind="parent",
                index=len(parents),
                content=content,
                heading_path=list(group["path"]),
                page=parent_units[0].page,
                page_end=parent_units[-1].page,
                token_count=count_tokens(content),
                content_hash=_hash(content),
                bbox=parent_units[0].bbox,
            )
            parents.append(parent)
            _emit_children(parent, parent_units, config, children)

    return ChunkSet(parents=parents, children=children)