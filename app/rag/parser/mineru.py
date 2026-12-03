"""MinerU 解析适配：docvortex.middle v2.0 -> ParsedDocument。

调用常驻 mineru-api 的 V1 Tasks API（默认 127.0.0.1:8001），
不在本项目 venv 里 import mineru，GPU/conda 环境保持隔离。

职责拆分：
- parse_document(path)：走 HTTP 提交任务、轮询、下载 middle_json；
- normalize_blocks(middle_json)：纯函数，把 pages[].blocks[] 规整成 ParsedBlock 列表。
  排序、span 拼接、类型映射、页眉页脚过滤都放在这里，方便不连服务做单测。
"""

import hashlib
import io
import json
import time
import zipfile
from pathlib import Path

import httpx

from app.config import settings
from app.rag.parser.base import ParsedBlock, ParsedDocument

# MinerU block.type -> 内部块类型。未列出的类型一律按正文处理。
BLOCK_TYPE_MAP = {
    "doc_title": "heading",
    "paragraph_title": "heading",
    "text": "text",
    "table": "table",
    "image": "image",
}


def _join_spans(content: list[dict] | str | None) -> str:
    """把 MinerU 的 content span 列表拼成纯文本。
    """
    # 形态 1：空值（图片块经常没有 content）
    if not content:
        return ""
    # 形态 2：已经是普通字符串，直接返回(剪枝操作)
    if isinstance(content, str):
        return content

    # 形态 3：span 列表
    parts: list[str] = []
    for span in content:
        if isinstance(span, str):
            parts.append(span)
            continue
        span_type=span.get("type")
        value=span.get("content") or ""
        # pptx 的 list 块会出现嵌套 span 列表，递归拼平；否则 join 会报
        # "expected str instance, list found"。
        if isinstance(value, list):
            value = _join_spans(value)
        if span_type=="text":
            parts.append(value)     # 原样拼，别加空格/换行
        elif span_type== "equation_inline":
            parts.append(f"${value}$")  # LaTeX 两端加 $
        elif span_type == "table_body":
            # 兜底：没有 structured_content 时至少保留表格 HTML，不能静默丢块。
            parts.append(value)

    return "".join(parts)


def _bbox_key(bbox: list | None) -> tuple | None:
    """把 bbox 变成可比较的 key，用于 middle/structured 两份结果对齐。"""
    if not bbox or len(bbox) != 4:
        return None
    return tuple(round(float(value), 3) for value in bbox)


def _find_structured_table(blocks: list[dict], raw: dict, ordinal: int) -> dict | None:
    """在同页的 structured_content 里找 middle_json 对应的表格块。

    优先按 bbox 精确匹配；bbox 对不上时按“本页第几张表”兜底。
    """
    tables = [block for block in blocks if block.get("type") == "table"]
    key = _bbox_key(raw.get("bbox"))
    if key is not None:
        for block in tables:
            if _bbox_key(block.get("bbox")) == key:
                return block
    return tables[ordinal] if ordinal < len(tables) else None


def _table_text_and_meta(block: dict) -> tuple[str, dict]:
    """structured_content 的表格 content 已是 Markdown，补 caption 和行列数。"""
    markdown = block.get("content") or ""
    if not isinstance(markdown, str):
        markdown = _join_spans(markdown)

    captions = [
        str(caption).strip()
        for caption in (block.get("captions") or [])
        if str(caption).strip()
    ]
    # caption 跟表格放在同一块里，符合设计文档 4.7。
    text = "\n".join([*captions, markdown]) if captions else markdown

    lines = [line for line in markdown.splitlines() if line.strip().startswith("|")]
    cols = len(lines[0].split("|")[1:-1]) if lines else 0
    # Markdown 表前两行是表头和分隔行，其余算正文行。
    rows = max(0, len(lines) - 2) if len(lines) >= 2 else len(lines)

    meta = {"table": True, "rows": rows, "cols": cols}
    if block.get("continues_prev"):
        meta["cross_page"] = True
    return text, meta



def normalize_blocks(
    middle_json: dict, structured: dict | None = None
) -> ParsedDocument:
    """把 middle_json 规整成 ParsedDocument。

    structured 是同一个 zip 里的 structured_content.json：
    表格在那里已经是 Markdown（带 captions / continues_prev），优先用它补表格块。
    """

    # 1. 遍历 pages[]，按 page_idx 升序、页内按 block index 升序，保证阅读顺序；
    # 2. page 转成 1-based（MinerU page_idx 从 0 开始）；
    # 3. block.type 经 BLOCK_TYPE_MAP 映射；heading 的 level 取 block.level；
    # 4. text 用 _join_spans 拼接；table/image/formula 的原始 content 先保留为文本；
    # 5. bbox 归一化值直接透传；
    # 6. 过滤页眉页脚/纯页码（同位置跨页重复的短文本等，见设计文档 4.13）；
    # 7. parser="mineru"，parser_version 取 middle_json 里的版本字段，page_count 取
    #    metadata.document.page_count（缺失时用 len(pages)）。

    # 旧版 MinerU 的 middle.json 是 pdf_info/para_blocks/spans 结构，
    # 字段完全不同；不拦住就会在下面静默产出空文档。
    if middle_json.get("schema") != "docvortex.middle":
        raise ValueError(f"不支持的 MinerU schema：{middle_json.get('schema')!r}")

    pages=middle_json.get("pages") or []
    # structured_content 按 page_idx 索引，只为表格块提供 Markdown 和 caption。
    structured_pages = {
        page.get("page_idx"): page
        for page in (structured or {}).get("pages", [])
    }

    blocks: list[ParsedBlock] = []
    for page in sorted(pages,key=lambda p:p.get("page_idx",0)):
        page_no =page.get("page_idx",0) + 1
        structured_blocks = (
            structured_pages.get(page.get("page_idx", 0), {}).get("blocks") or []
        )
        table_ordinal = 0

        raw_blocks=page.get("blocks") or []
        for raw in sorted(raw_blocks,key=lambda b:b.get("index",0)):
            raw_type=raw.get("type","text")
            block_type=BLOCK_TYPE_MAP.get(raw_type,"text")
            text= _join_spans(raw.get("content"))
            meta: dict = {}

            if raw_type == "table":
                # middle_json 的表格是 HTML，structured_content 里是 Markdown；
                # 两份结果按 bbox / 本页表格序号对齐。
                matched = _find_structured_table(
                    structured_blocks, raw, table_ordinal
                )
                table_ordinal += 1
                if matched is not None:
                    text, meta = _table_text_and_meta(matched)
                else:
                    meta = {"table": True}

            if not text.strip():
                continue
            blocks.append(ParsedBlock(
                type=block_type,
                text=text,
                page=page_no,
                level = raw.get("level") if block_type == "heading" else None,
                bbox=raw.get("bbox",None),
                meta=meta,
            ))

    metadata = middle_json.get("metadata") or {}
    document_meta = metadata.get("document") or {}
    page_count = document_meta.get("page_count") or len(pages)
    # 2.0 是 schema 版本；真正的解析器版本在 metadata.producer.version（如 4.2.3）。
    producer = metadata.get("producer") or {}

    return  ParsedDocument(
        blocks=blocks,
        page_count=page_count,
        parser="mineru",
        parser_version=producer.get("version") or "unknown",
    )






def parse_document(path: Path) -> ParsedDocument:
    """原始文件 -> mineru-api（V1 Tasks API）-> normalize_blocks。

    流程：建任务 -> 上传 -> 轮询 -> 下载 zip 里的 middle_json。
    任何一步失败都抛出明确异常，worker 会把文档标记为 failed。
    """
    data = path.read_bytes()
    base = settings.mineru_api_url.rstrip("/")
    api_headers = {}
    if settings.mineru_api_key:
        api_headers["Authorization"] = f"Bearer {settings.mineru_api_key}"
    deadline = time.monotonic() + settings.mineru_api_timeout

    with httpx.Client(timeout=settings.mineru_api_timeout) as client:
        # ① 建任务：只声明输入；file_name 必须是 basename，不能带路径。
        create = client.post(
            f"{base}/v1/tasks",
            headers=api_headers,
            json={
                "tier": settings.mineru_tier,
                "output_formats": ["default"],
                "files": [
                    {
                        "file_name": path.name,
                        "bytes": len(data),
                        "sha256sum": hashlib.sha256(data).hexdigest(),
                    }
                ],
            },
        )
        if create.status_code != 202:
            raise RuntimeError(
                f"MinerU 建任务失败：HTTP {create.status_code} {create.text[:500]}"
            )
        task = create.json()
        task_id = task["task_id"]
        file_entry = task["files"][0]

        # ② 上传（如果有链接的话）。
        # 服务端按 sha256 去重：同一文件已上传过时不再给 upload，任务直接 pending。
        upload = file_entry.get("upload")
        if upload and upload.get("url"):
            upload_url = upload["url"]
            if not upload_url.startswith("http"):
                upload_url = f"{base}/{upload_url.lstrip('/')}"
            uploaded = client.put(
                upload_url,
                content=data,
                headers=dict(upload.get("headers") or {}),
            )
            if uploaded.status_code != 200:
                raise RuntimeError(
                    f"MinerU 上传失败：HTTP {uploaded.status_code} {uploaded.text[:500]}"
                )
        elif file_entry.get("status") not in ("pending", "running", "completed"):
            raise RuntimeError(f"MinerU 未返回上传地址：{file_entry}")

        # ③ 轮询：单文件任务看 files[0].status；completed/failed/canceled 是终态。
        detail: dict = {}
        file_info: dict = {}
        while time.monotonic() < deadline:
            try:
                poll = client.get(f"{base}/v1/tasks/{task_id}", headers=api_headers)
            except httpx.HTTPError:
                # 服务偶发断连（例如重启）先等下一轮，总超时仍会兜底。
                time.sleep(2)
                continue
            if poll.status_code != 200:
                raise RuntimeError(
                    f"MinerU 查询任务失败：HTTP {poll.status_code} {poll.text[:500]}"
                )
            detail = poll.json()
            file_info = detail["files"][0]
            if file_info.get("status") in ("completed", "failed", "canceled"):
                break
            time.sleep(2)
        else:
            raise TimeoutError(
                f"MinerU 解析超时（{settings.mineru_api_timeout:g}s）：task_id={task_id}"
            )

        if file_info.get("status") != "completed":
            error = file_info.get("error") or detail.get("error") or {}
            raise RuntimeError(f"MinerU 解析失败：{file_info.get('status')} {error}")

        # ④ 下载结果：result_url 返回 zip，真正的 middle_json 在包内。
        result_url = file_info.get("result_url") or ""
        if not result_url:
            raise RuntimeError(f"MinerU 任务完成但没有 result_url：{file_info}")
        if not result_url.startswith("http"):
            result_url = f"{base}/{result_url.lstrip('/')}"
        download = client.get(result_url, headers=api_headers)
        if download.status_code != 200:
            raise RuntimeError(
                f"MinerU 下载结果失败：HTTP {download.status_code} {download.text[:500]}"
            )

        with zipfile.ZipFile(io.BytesIO(download.content)) as bundle:
            names = bundle.namelist()
            if "middle_json.json" not in names:
                raise RuntimeError(f"MinerU 结果缺少 middle_json.json，包内文件：{names}")
            middle_json = json.loads(bundle.read("middle_json.json").decode("utf-8"))
            # structured_content.json 的表格 content 已经是 Markdown，
            # 比 middle_json 的 table_body HTML 更容易入库；其他块仍以 middle_json 为准。
            structured_json = None
            if "structured_content.json" in names:
                structured_json = json.loads(
                    bundle.read("structured_content.json").decode("utf-8")
                )

    return normalize_blocks(middle_json, structured_json)