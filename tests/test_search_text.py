"""上传链路写入 search_text 的集成测试。

用假 embedding 避免网络调用；真实 PostgreSQL 验证：
- 子块落库时 search_text 非空；
- search_tsv 生成列由数据库自动填充；
- 停用词被过滤。
"""

import uuid

from app.database import SessionLocal
from app.embeddings import EMBED_DIMS
from app.models import DocumentChunk


class FakeEmbeddings:
    model = "fake-embedding-model"

    def embed_documents(self, texts, chunk_size=None):
        # 维度必须与 Vector(1024) 一致；内容不影响本测试。
        return [[0.1] * EMBED_DIMS for _ in texts]


def test_upload_writes_search_text(register, upload, monkeypatch):
    from app.rag import indexer

    # pipeline 内部通过 indexer.get_embeddings() 取客户端，替换它即可拦截网络。
    monkeypatch.setattr(indexer, "get_embeddings", lambda: FakeEmbeddings())

    _uid, token, _ = register()
    marker = f"配置管理{uuid.uuid4().hex[:6]}"
    body = f"数据库的{marker}说明。\n\n向量检索使用余弦距离。".encode()

    r = upload(token, "note.txt", body, scope="private")
    assert r.status_code == 202, r.text
    doc_id = r.json()["id"]

    with SessionLocal() as db:
        children = (
            db.query(DocumentChunk)
            .filter_by(document_id=doc_id, chunk_kind="child")
            .all()
        )

        assert children, "应至少切出一个子块"
        # 子块都写入了分词结果，生成列由 DB 自动同步。
        assert all(child.search_text for child in children)
        assert all(child.search_tsv is not None for child in children)

        joined = " ".join(child.search_text for child in children)
        tokens = joined.split()
        # 停用词「的」不应进入检索词串。
        assert "的" not in tokens
        # cut_for_search 可能切出「数据库」或「数据」，两者都算命中。
        assert "数据库" in joined or "数据" in joined