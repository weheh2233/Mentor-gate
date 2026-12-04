"""hybrid 检索端到端测试：假 embedding、真实 PostgreSQL。

验证 dense + lexical → RRF → 父块扩展，以及 ACL 在两条路径上都生效。
"""

import uuid

from app.database import SessionLocal
from app.embeddings import EMBED_DIMS
from app.models import Document, DocumentChunk
from app.rag import retrieval
from app.rag.indexer import tokenize


class FakeEmbeddings:
    def __init__(self):
        self.queries = 0

    def embed_query(self, query):
        self.queries += 1
        return [0.1] * EMBED_DIMS


def _make_doc(db, *, owner_id: int | None, marker: str) -> tuple[int, int, int]:
    """造一份文档：1 个父块 + 1 个子块，子块 embedding 固定。"""
    doc = Document(
        title=f"hybrid-{marker}",
        source=f"hybrid-{marker}.txt",
        file_type="txt",
        scope="global" if owner_id is None else "private",
        owner_id=owner_id,
        status="ready",
    )
    db.add(doc)
    db.flush()

    parent_text = f"{marker} 的父块完整内容"
    parent = DocumentChunk(
        document_id=doc.id,
        chunk_kind="parent",
        chunk_index=0,
        content=parent_text,
        heading_path=["第1章"],
        page=1,
        scope=doc.scope,
        owner_id=owner_id,
        meta={"page_end": 1},
    )
    db.add(parent)
    db.flush()

    child_text = f"{marker} 的子块说明"
    child = DocumentChunk(
        document_id=doc.id,
        chunk_kind="child",
        chunk_index=1,
        content=child_text,
        embedding=[0.1] * EMBED_DIMS,
        search_text=tokenize(child_text),
        heading_path=["第1章"],
        page=1,
        parent_chunk_id=parent.id,
        scope=doc.scope,
        owner_id=owner_id,
    )
    db.add(child)
    db.commit()
    return doc.id, parent.id, child.id


def _cleanup(db, doc_ids: list[int]) -> None:
    db.query(DocumentChunk).filter(DocumentChunk.document_id.in_(doc_ids)).delete(
        synchronize_session=False
    )
    db.query(Document).filter(Document.id.in_(doc_ids)).delete(
        synchronize_session=False
    )
    db.commit()


def test_hybrid_search_expands_parents_and_respects_acl(register, monkeypatch):
    uid_a, _, _ = register()
    uid_b, _, _ = register()
    marker = f"zq{uuid.uuid4().hex}"

    with SessionLocal() as db:
        global_doc, _, global_child = _make_doc(db, owner_id=None, marker=marker)
        a_doc, _, _ = _make_doc(db, owner_id=uid_a, marker=marker)
        b_doc, _, _ = _make_doc(db, owner_id=uid_b, marker=marker)

    fake = FakeEmbeddings()
    monkeypatch.setattr(retrieval, "get_embeddings", lambda: fake)
    # rerank 有独立单测；这里关闭，避免测试访问网络。
    monkeypatch.setattr(retrieval.settings, "rag_rerank_enabled", False)

    try:
        with SessionLocal() as db:
            hits = retrieval.search_knowledge(db, query=marker, user_id=uid_a)

        assert hits
        assert fake.queries == 1  # dense 路只 embed 一次

        doc_ids = {hit["document_id"] for hit in hits}
        assert global_doc in doc_ids
        assert a_doc in doc_ids
        assert b_doc not in doc_ids

        # 返回父块内容（不是子块），并带 RRF 分数与命中子块。
        by_doc = {hit["document_id"]: hit for hit in hits}
        assert by_doc[global_doc]["content"] == f"{marker} 的父块完整内容"
        assert by_doc[global_doc]["matched_child"]["id"] == global_child
        assert by_doc[global_doc]["score"] > 0
        assert by_doc[global_doc]["locator"] == {"page_end": 1}
        assert by_doc[global_doc]["heading_path"] == ["第1章"]
        assert by_doc[global_doc]["page"] == 1
        assert by_doc[global_doc]["page_end"] == 1
        assert by_doc[global_doc]["matched_child"]["page"] == 1
    finally:
        with SessionLocal() as db:
            _cleanup(db, [global_doc, a_doc, b_doc])