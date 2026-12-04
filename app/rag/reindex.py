"""Phase C reindex：不重新解析、不重新切块，只重算 search_text / embedding。

用法：
    python -m app.rag.reindex --all --mode search-text
    python -m app.rag.reindex --document-id 42 --mode both
    python -m app.rag.reindex --all --mode embedding

设计：
- search_text 只处理子块，父块保持 NULL；
- embedding 走 indexer.embed_children，天然带缓存；模型不变时重复跑不会重复调 API；
- 每份文档单独 Session + commit，单份失败不影响已完成的文档。
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable

from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models import Document, DocumentChunk
from app.rag.indexer import embed_children, tokenize

MODES = ("search-text", "embedding", "both")


def _document_ids(
    db: Session, all_documents: bool, document_id: int | None
) -> list[int]:
    """取待处理文档：只处理 ready，避免碰到解析/入库中的半成品。"""
    query = db.query(Document.id).filter(Document.status == "ready")
    if not all_documents:
        query = query.filter(Document.id == document_id)
    return [row[0] for row in query.order_by(Document.id).all()]


def reindex_document(db: Session, document_id: int, mode: str) -> int:
    """重算一份文档的子块，返回处理的子块数。

    search_text 更新后，search_tsv 生成列由 PostgreSQL 自动同步，不需要手动写。
    """
    chunks = (
        db.query(DocumentChunk)
        .filter_by(document_id=document_id, chunk_kind="child")
        .order_by(DocumentChunk.chunk_index)
        .all()
    )

    if mode in ("search-text", "both"):
        for chunk in chunks:
            chunk.search_text = tokenize(chunk.content)

    if mode in ("embedding", "both"):
        # embed_children 返回顺序与 chunks 一致；命中缓存时不会调用 API。
        vectors = embed_children(db, chunks)
        for chunk, vector in zip(chunks, vectors):
            chunk.embedding = vector

    db.commit()
    return len(chunks)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="重算文档子块的 search_text / embedding（不重新解析）"
    )
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--all", action="store_true", help="处理所有 ready 文档")
    scope.add_argument("--document-id", type=int, help="只处理指定文档")
    parser.add_argument(
        "--mode",
        choices=MODES,
        default="both",
        help="重算哪一项：search-text / embedding / both（默认）",
    )
    return parser


def main(argv: Iterable[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)

    with SessionLocal() as db:
        ids = _document_ids(db, args.all, args.document_id)

    if not ids:
        print("没有可处理的文档")
        return 0

    total = 0
    failed = 0
    for index, doc_id in enumerate(ids, start=1):
        # 每份文档独立 Session：一份失败只回滚自己。
        with SessionLocal() as db:
            try:
                count = reindex_document(db, doc_id, args.mode)
            except Exception as exc:  # noqa: BLE001 - CLI 需要继续处理下一份
                db.rollback()
                failed += 1
                print(f"[{index}/{len(ids)}] document {doc_id} 失败：{exc}")
                continue

        total += count
        print(f"[{index}/{len(ids)}] document {doc_id}: {count} 个子块")

    print(f"完成：{total} 个子块，模式 {args.mode}，失败 {failed} 份")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())