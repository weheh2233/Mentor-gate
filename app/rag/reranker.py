"""DashScope 文本重排序（rerank）。

检索是同步链路，这里用同步 httpx 调用；不引入 dashscope SDK。
接口失败由调用方（retrieval）回退到 RRF 顺序，reranker 不是强依赖。
"""

from __future__ import annotations

import logging

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

RERANK_URL = (
    "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"
)
# 单批文档数；控制请求体大小，避免一次塞太多长文本。
BATCH_SIZE = 10


class RerankError(RuntimeError):
    """rerank 服务不可用或返回格式异常。调用方应降级，不阻断检索。"""


def _call(query: str, documents: list[str]) -> list[tuple[int, float]]:
    """调一次 API，返回批内 (index, score) 列表。"""
    payload = {
        "model": settings.rag_rerank_model,
        "input": {"query": query, "documents": documents},
        "parameters": {"return_documents": False},
    }
    try:
        response = httpx.post(
            RERANK_URL,
            headers={"Authorization": f"Bearer {settings.embedding_model_api_key}"},
            json=payload,
            timeout=settings.rag_rerank_timeout,
        )
        response.raise_for_status()
        results = response.json()["output"]["results"]
    except Exception as exc:
        raise RerankError(f"rerank 调用失败：{exc}") from exc

    return [
        (int(item["index"]), float(item["relevance_score"]))
        for item in results
    ]


def rerank(
    query: str, documents: list[str], top_n: int | None = None
) -> list[tuple[int, float]]:
    """对 documents 重新打分，返回按分数降序的 (全局 index, score)。

    index 是传入 documents 的下标；分批调用后会把批内下标偏移回全局下标。
    """
    if not documents:
        return []

    scored: list[tuple[int, float]] = []
    for start in range(0, len(documents), BATCH_SIZE):
        batch = documents[start : start + BATCH_SIZE]
        for index, score in _call(query, batch):
            scored.append((start + index, score))

    scored.sort(key=lambda item: item[1], reverse=True)
    if top_n is not None:
        scored = scored[:top_n]
    return scored