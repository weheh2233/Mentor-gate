"""lexical 候选的集成测试：GIN 命中 + ACL。

不调 embedding：只验证 search_tsv、to_tsquery 和权限过滤。
"""

import uuid

from app.database import SessionLocal
from app.models import Document, DocumentChunk
from app.rag.indexer import tokenize
from app.rag.retrieval import _lexical_candidates


def _make_doc(db, *, owner_id: int | None, marker: str) -> tuple[int, int]:
    """造一份文档 + 一个子块；global 文档 owner_id 为空。"""
    doc = Document(
        title=f"lexical-{marker}",
        source=f"lexical-{marker}.txt",
        file_type="txt",
        scope="global" if owner_id is None else "private",
        owner_id=owner_id,
        status="ready",
    )
    db.add(doc)
    db.flush()

    child = DocumentChunk(
        document_id=doc.id,
        chunk_kind="child",
        chunk_index=0,
        content=f"{marker} 的说明文本",
        search_text=tokenize(f"{marker} 的说明文本"),
        scope=doc.scope,
        owner_id=owner_id,
    )
    db.add(child)
    db.commit()
    return doc.id, child.id


def _cleanup(db, doc_ids: list[int]) -> None:
    db.query(DocumentChunk).filter(DocumentChunk.document_id.in_(doc_ids)).delete(
        synchronize_session=False
    )
    db.query(Document).filter(Document.id.in_(doc_ids)).delete(
        synchronize_session=False
    )
    db.commit()


def test_lexical_candidates_hits_and_respects_acl(register):
    uid_a, _, _ = register()
    uid_b, _, _ = register()
    # 纯 hex 作为唯一词，避免命中开发库中已有的通用中文词。
    marker = f"zq{uuid.uuid4().hex}"

    with SessionLocal() as db:
        global_doc, global_child = _make_doc(db, owner_id=None, marker=marker)
        a_doc, a_child = _make_doc(db, owner_id=uid_a, marker=marker)
        b_doc, b_child = _make_doc(db, owner_id=uid_b, marker=marker)

    try:
        with SessionLocal() as db:
            hits = _lexical_candidates(db, query=marker, user_id=uid_a)

        # 能看到 global 和自己的 private，看不到别人的 private。
        assert global_child in hits
        assert a_child in hits
        assert b_child not in hits
    finally:
        with SessionLocal() as db:
            _cleanup(db, [global_doc, a_doc, b_doc])