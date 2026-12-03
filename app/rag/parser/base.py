"""解析层的统一数据契约。

不同解析器（MinerU / 纯文本兜底）都产出 ParsedDocument；
chunker 只认这里的数据结构，不关心原始文件格式。
"""

from dataclasses import dataclass, field
from typing import Literal

# heading=标题，text=正文，table/image/formula/code 对应特殊块。
BlockType = Literal["heading", "text", "table", "image", "formula", "code"]


@dataclass(slots=True)
class ParsedBlock:
    """阅读顺序上的一个语义块。"""

    type: BlockType
    text: str
    page: int  # 1-based 页码
    # 仅对heading 有意义：标题层级（MinerU 的 level）。
    level: int | None = None
    # [x0, y0, x1, y1]，归一化到 0~1；跨页块只记起始页的 bbox。
    # bbox 是 bounding box（外接矩形 / 边界框） 的缩写，用来说明「这个块在页面上的哪一块地方」
    # 可以给前端高亮的时候用：前端直接链接跳转到这个文件的某一行那一句高亮
    bbox: list[float] | None = None
    is_list: bool = False
    is_code: bool = False
    # 标题栈扫描时由 chunker.build_heading_paths 填充；parser 不负责。
    heading_path: list[str] = field(default_factory=list)
    # 扩展信息：表格 rows/cols、代码 language、公式/图片标记等。
    meta: dict = field(default_factory=dict)


@dataclass(slots=True)
class ParsedDocument:
    """一份文档的解析结果。blocks 必须已按阅读顺序排好。"""

    blocks: list[ParsedBlock]
    page_count: int
    parser: str           # "mineru" / "plain"
    parser_version: str
    language: str | None = None