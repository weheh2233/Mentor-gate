"""reranker 单测：mock httpx，不访问网络。"""

import pytest

from app.rag import reranker


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def test_rerank_sorts_by_score_desc(monkeypatch):
    def fake_post(url, headers, json, timeout):
        return FakeResponse(
            {
                "output": {
                    "results": [
                        {"index": 0, "relevance_score": 0.1},
                        {"index": 1, "relevance_score": 0.9},
                    ]
                }
            }
        )

    monkeypatch.setattr(reranker.httpx, "post", fake_post)
    assert reranker.rerank("q", ["a", "b"]) == [(1, 0.9), (0, 0.1)]


def test_rerank_empty_documents():
    assert reranker.rerank("q", []) == []


def test_rerank_batches_use_global_index(monkeypatch):
    def fake_post(url, headers, json, timeout):
        count = len(json["input"]["documents"])
        return FakeResponse(
            {
                "output": {
                    "results": [
                        {"index": i, "relevance_score": 0.5} for i in range(count)
                    ]
                }
            }
        )

    monkeypatch.setattr(reranker.httpx, "post", fake_post)
    documents = [f"doc-{i}" for i in range(12)]  # 超过 BATCH_SIZE，触发两批
    indexes = {index for index, _ in reranker.rerank("q", documents)}
    assert indexes == set(range(12))


def test_rerank_wraps_http_error(monkeypatch):
    def fake_post(url, headers, json, timeout):
        raise RuntimeError("network down")

    monkeypatch.setattr(reranker.httpx, "post", fake_post)
    with pytest.raises(reranker.RerankError):
        reranker.rerank("q", ["a"])