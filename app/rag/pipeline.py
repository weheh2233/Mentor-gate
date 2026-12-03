"""文档入库处理：解析 → 切块 → 向量化 → 落库。

Phase A 是临时实现：复用旧的 loader/splitter/embedding 跑通整条异步链路。
Phase B 会把函数内部替换成 parser/mineru + 父子块 chunker + indexer，
但 `process_document()` 的签名不变，所以 worker 和接口都不用改。
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.embeddings import EMBED_BATCH_SIZE, get_embeddings
from app.models import Document, DocumentChunk
from app.rag import storage
from app.rag.chunker import chunk_document
from app.rag.loader import UnsupportedFormatError
from app.rag.parser.base import ParsedDocument
from app.rag.parser.local import parse_markdown, parse_text
from app.rag.parser.mineru import parse_document

# 这些格式交给 MinerU；txt/md 直接本地解析。
MINERU_FILE_TYPES = frozenset({"pdf", "docx", "pptx"})


class EmptyDocumentError(Exception):
    """解析后没有可用文本。重试也不会成功，worker 应直接标记终态失败。"""


def _advance(db: Session, document: Document, status: str) -> None:
    """推进文档状态并提交，让前端的轮询能及时看到进度。"""
    document.status = status
    db.commit()


def _parse_to_document(document: Document) -> ParsedDocument:
    """按文件类型选择解析器，统一产出 ParsedDocument。"""
    if not document.original_path:
        raise FileNotFoundError(f"文档 {document.id} 缺少原始文件路径")

    if document.file_type in MINERU_FILE_TYPES:
        # MinerU 需要真实文件路径，不能只传字节流。
        return parse_document(storage.original_file_path(document.original_path))

    data = storage.read_original(document.original_path)
    if document.file_type == "md":
        return parse_markdown(document.source, data)
    if document.file_type == "txt":
        return parse_text(document.source, data)

    raise UnsupportedFormatError(document.file_type)


def _embedding_text(chunk) -> str:
    """向量化输入 = 标题路径 + 正文；存库的 content 不受影响。"""
    if chunk.heading_path:
        return " > ".join(chunk.heading_path) + "\n" + chunk.content
    return chunk.content


def process_document(db: Session, document_id: int) -> None:
    """RAG核心函数：处理一份已上传文档。成功置 ready；失败置 failed 并把异常抛给 worker。"""
    document = db.get(Document, document_id)
    if document is None:
        raise ValueError(f"文档不存在：{document_id}")
    if not document.original_path:
        # 没有原文件就无法重解析，属于存储层不可恢复错误。
        raise FileNotFoundError(f"文档 {document_id} 缺少原始文件路径")

    try:
        # --- 1. 解析 ---
        _advance(db, document, "parsing")
        parsed = _parse_to_document(document)
        document.page_count = parsed.page_count
        document.parse_engine = parsed.parser
        document.parse_version = parsed.parser_version

        # --- 2. 切块 ---
        _advance(db, document, "chunking")
        chunk_set = chunk_document(parsed)
        if not chunk_set.children:
            raise EmptyDocumentError(f"「{document.source}」没有解析出可用文本")

        # --- 3. 向量化（只算子块） ---
        _advance(db, document, "indexing")
        texts = [_embedding_text(child) for child in chunk_set.children]
        vectors = get_embeddings().embed_documents(texts, chunk_size=EMBED_BATCH_SIZE)

        # --- 4. 落库 ---
        # 幂等：重跑前先删旧 chunk，避免撞 (document_id, chunk_kind, chunk_index)。
        db.query(DocumentChunk).filter_by(document_id=document.id).delete()
        db.flush()

        # 4.1 父块先入库：embedding 为 NULL，只做上下文容器。
        parent_rows: list[DocumentChunk] = []
        for parent in chunk_set.parents:
            row = DocumentChunk(
                document_id=document.id,
                chunk_kind="parent",
                chunk_index=parent.index,
                content=parent.content,
                embedding=None,
                heading_path=parent.heading_path,
                page=parent.page,
                token_count=parent.token_count,
                content_hash=parent.content_hash,
                scope=document.scope,   # 冗余权限字段，检索时免 join
                owner_id=document.owner_id,
                meta={"page_end": parent.page_end, "bbox": parent.bbox},
            )
            db.add(row)
            parent_rows.append(row)

        # flush 让父块拿到数据库 id；同一事务内立刻可见。
        db.flush()
        parent_ids = {
            chunk.index: row.id
            for chunk, row in zip(chunk_set.parents, parent_rows)
        }

        # 4.2 子块入库：parent_chunk_id 由 chunker 的 parent_index 映射而来。
        for child, vector in zip(chunk_set.children, vectors):
            db.add(
                DocumentChunk(
                    document_id=document.id,
                    chunk_kind="child",
                    chunk_index=child.index,
                    content=child.content,
                    embedding=vector,
                    parent_chunk_id=parent_ids[child.parent_index],
                    heading_path=child.heading_path,
                    page=child.page,
                    token_count=child.token_count,
                    content_hash=child.content_hash,
                    scope=document.scope,
                    owner_id=document.owner_id,
                    meta={
                        **child.meta,
                        # 子块在父块文本里的字符区间，检索时围绕它截断父块
                        "parent_offset": (
                            list(child.parent_offset) if child.parent_offset else None
                        ),
                        "page_end": child.page_end,
                        "bbox": child.bbox,
                    },
                )
            )

        # chunk_count 记子块数：检索/展示都以子块为单位。
        document.chunk_count = len(chunk_set.children)
        document.status = "ready"
        document.error = None
        document.ingested_at = datetime.now(UTC)
        db.commit()
    except Exception as exc:
        # 先把已做的中途状态（状态字段、半截 chunk）全部回滚，再记终态失败。
        db.rollback()
        failed = db.get(Document, document_id)
        if failed is not None:
            failed.status = "failed"
            failed.error = str(exc)[:2000]
            db.commit()
        raise