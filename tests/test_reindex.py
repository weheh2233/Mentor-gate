"""reindex 集成测试：真实 PostgreSQL、假 embedding。

覆盖：
- search-text 只处理子块、父块保持 NULL、重复执行幂等；
- embedding 模式第一次调 API，第二次全部命中缓存。
"""

from types import SimpleNamespace

from app.database import SessionLocal
from app.embeddings import EMBED_DIMS
from app.models import Document, DocumentChunk, EmbeddingCache
from app.rag import indexer
from app.rag.reindex import reindex_document

CHILD_CONTENTS = ("数据库配置管理", "向量检索使用余弦距离")


class FakeEmbeddings:
    model = "fake-reindex-model"

    def __init__(self):
        self.calls = 0

    def embed_documents(self, texts, chunk_size=None):
        self.calls += 1
        return [[0.2] * EMBED_DIMS for _ in texts]


def _create_document(db) -> int:
    """造一份 global 文档：1 个父块 + 2 个子块，search_text 为空。"""
    doc = Document(
        title="reindex-test",
        source="reindex-test.txt",
        file_type="txt",
        scope="global",
        owner_id=None,
        status="ready",
    )
    db.add(doc)
    db.flush()

    parent = DocumentChunk(
        document_id=doc.id,
        chunk_kind="parent",
        chunk_index=0,
        content="父块内容",
        heading_path=["第1章"],
        scope="global",
        owner_id=None,
    )
    db.add(parent)
    db.flush()

    for index, content in enumerate(CHILD_CONTENTS, start=1):
        db.add(
            DocumentChunk(
                document_id=doc.id,
                chunk_kind="child",
                chunk_index=index,
                content=content,
                heading_path=["第1章"],
                parent_chunk_id=parent.id,
                scope="global",
                owner_id=None,
            )
        )

    db.commit()
    return doc.id


def _cache_keys(model: str) -> list[str]:
    """与 reindex_document 内部一致的缓存 key，用于测试后清理。"""
    return [
        indexer.cache_key(
            indexer.embedding_input(
                SimpleNamespace(heading_path=["第1章"], content=content)
            ),
            model,
        )
        for content in CHILD_CONTENTS
    ]


def _cleanup(db, doc_id: int, keys: list[str]) -> None:
    db.query(DocumentChunk).filter_by(document_id=doc_id).delete()
    db.query(Document).filter_by(id=doc_id).delete()
    if keys:
        db.query(EmbeddingCache).filter(EmbeddingCache.text_hash.in_(keys)).delete(
            synchronize_session=False
        )
    db.commit()


def test_search_text_mode_fills_children_only_and_is_idempotent():
    with SessionLocal() as db:
        doc_id = _create_document(db)

    try:
        with SessionLocal() as db:
            assert reindex_document(db, doc_id, "search-text") == 2

        with SessionLocal() as db:
            rows = db.query(DocumentChunk).filter_by(document_id=doc_id).all()
            children = [row for row in rows if row.chunk_kind == "child"]
            parents = [row for row in rows if row.chunk_kind == "parent"]
            first = [child.search_text for child in children]
            assert all(first)
            assert all(parent.search_text is None for parent in parents)

        # 重跑一次，结果必须完全一致。
        with SessionLocal() as db:
            reindex_document(db, doc_id, "search-text")

        with SessionLocal() as db:
            second = [
                child.search_text
                for child in db.query(DocumentChunk)
                .filter_by(document_id=doc_id, chunk_kind="child")
                .order_by(DocumentChunk.chunk_index)
            ]
        assert second == first
    finally:
        with SessionLocal() as db:
            _cleanup(db, doc_id, [])


def test_embedding_mode_reuses_cache(monkeypatch):
    fake = FakeEmbeddings()
    monkeypatch.setattr(indexer, "get_embeddings", lambda: fake)
    keys = _cache_keys(fake.model)

    with SessionLocal() as db:
        doc_id = _create_document(db)

    try:
        with SessionLocal() as db:
            reindex_document(db, doc_id, "embedding")
        assert fake.calls == 1

        with SessionLocal() as db:
            children = (
                db.query(DocumentChunk)
                .filter_by(document_id=doc_id, chunk_kind="child")
                .all()
            )
            assert all(child.embedding is not None for child in children)

        # 第二次全部命中缓存，不应再调用 API。
        with SessionLocal() as db:
            reindex_document(db, doc_id, "embedding")
        assert fake.calls == 1
    finally:
        with SessionLocal() as db:
            _cleanup(db, doc_id, keys)