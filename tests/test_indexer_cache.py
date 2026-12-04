"""embedding 缓存与 embed_children 的集成测试。

真实 PostgreSQL + 假 embedding：不访问网络，只验证缓存命中、去重和顺序。
测试数据用 uuid 生成唯一文本，结束后按 key 清理，不污染开发库。
"""

import uuid
from types import SimpleNamespace

import pytest

from app.database import SessionLocal
from app.embeddings import EMBED_DIMS
from app.models import EmbeddingCache
from app.rag import indexer


class FakeEmbeddings:
    """记录调用次数与每批大小，不访问网络。"""

    model = "fake-embedding-model"

    def __init__(self):
        self.calls = 0
        self.batch_sizes: list[int] = []

    def embed_documents(self, texts, chunk_size=None):
        self.calls += 1
        self.batch_sizes.append(len(texts))
        # 用文本长度生成可断言的向量，长度固定为 EMBED_DIMS。
        return [[float(len(text))] * EMBED_DIMS for text in texts]


@pytest.fixture
def fake_embeddings(monkeypatch):
    fake = FakeEmbeddings()
    # embed_children 内部调用模块级 get_embeddings()，替换它即可拦截网络。
    monkeypatch.setattr(indexer, "get_embeddings", lambda: fake)
    return fake


def _cleanup(db, keys):
    """删掉本次测试写入的缓存行，避免污染开发库。"""
    db.query(EmbeddingCache).filter(EmbeddingCache.text_hash.in_(keys)).delete(
        synchronize_session=False
    )
    db.commit()


def test_store_then_fetch_roundtrip(fake_embeddings):
    key = indexer.cache_key(f"roundtrip-{uuid.uuid4().hex}", fake_embeddings.model)
    vector = [0.5] * EMBED_DIMS

    with SessionLocal() as db:
        try:
            indexer.store_cached(db, fake_embeddings.model, [(key, vector)])
            db.flush()
            assert indexer.fetch_cached(db, [key])[key] == vector
        finally:
            _cleanup(db, [key])


def test_embed_children_dedupes_and_hits_cache(fake_embeddings):
    unique = uuid.uuid4().hex
    children = [
        SimpleNamespace(heading_path=["第1章"], content=f"数据库配置-{unique}"),
        SimpleNamespace(heading_path=["第1章"], content=f"向量检索-{unique}"),
        # 第三块与第一块文本相同，用于验证去重。
        SimpleNamespace(heading_path=["第1章"], content=f"数据库配置-{unique}"),
    ]
    keys = [
        indexer.cache_key(indexer.embedding_input(child), fake_embeddings.model)
        for child in children
    ]

    with SessionLocal() as db:
        try:
            first = indexer.embed_children(db, children)
            db.commit()

            # 3 个块只有 2 段不同文本：API 调用一次、批量 2 条。
            assert fake_embeddings.calls == 1
            assert fake_embeddings.batch_sizes == [2]
            assert len(first) == 3
            assert first[0] == first[2]

            second = indexer.embed_children(db, children)

            # 第二次全部命中缓存，不再调用 API，顺序与内容保持不变。
            assert fake_embeddings.calls == 1
            assert second == first
        finally:
            _cleanup(db, keys)