"""RAG 检索评估：dense / lexical / hybrid(RRF) / hybrid+rerank 对比。

用法：
    python -m scripts.eval_retrieval

评估集在 eval/rag_eval.json；命中判断是「返回父块的 content 中出现任一期
望关键词」，命中排名用于计算 MRR。hybrid_rerank 会真实调用 rerank API。
"""

from __future__ import annotations

import json
from pathlib import Path

from app.database import SessionLocal
from app.rag.retrieval import (
    RRF_K,
    _dense_candidates,
    _expand_parents,
    _lexical_candidates,
    _rerank_children,
)

EVAL_PATH = Path(__file__).resolve().parent.parent / "eval" / "rag_eval.json"
USER_ID = 1
TOP_N = 5
MODES = ("dense", "lexical", "hybrid", "hybrid_rerank")


def _weighted_rrf(
    dense_ids: list[int],
    lexical_ids: list[int],
    weight_dense: float,
    weight_lexical: float,
    k: int = RRF_K,
) -> list[tuple[int, float]]:
    """加权 RRF：score = Σ weight / (k + rank)。"""
    scores: dict[int, float] = {}

    for rank, chunk_id in enumerate(dense_ids, start=1):
        if weight_dense:
            scores[chunk_id] = scores.get(chunk_id, 0.0) + weight_dense / (k + rank)

    for rank, chunk_id in enumerate(lexical_ids, start=1):
        if weight_lexical:
            scores[chunk_id] = scores.get(chunk_id, 0.0) + weight_lexical / (k + rank)

    return sorted(scores.items(), key=lambda item: item[1], reverse=True)


def _hit_rank(hits: list[dict], expect: list[str]) -> int | None:
    """返回第一个命中父块的 1-based 排名；未命中返回 None。"""
    for rank, hit in enumerate(hits[:TOP_N], start=1):
        content = hit["content"].lower()
        if any(keyword.lower() in content for keyword in expect):
            return rank
    return None


def _search(db, query: str, dense_ids, lexical_ids, mode: str) -> list[dict]:
    if mode == "dense":
        ranked = _weighted_rrf(dense_ids, [], 1.0, 0.0)
    elif mode == "lexical":
        ranked = _weighted_rrf([], lexical_ids, 0.0, 1.0)
    else:
        ranked = _weighted_rrf(dense_ids, lexical_ids, 1.0, 1.0)
        if mode == "hybrid_rerank":
            ranked = _rerank_children(db, query, ranked)
    return _expand_parents(db, ranked, user_id=USER_ID)


def main() -> None:
    data = json.loads(EVAL_PATH.read_text(encoding="utf-8"))
    items = data["items"]
    stats = {mode: {"hits": 0, "rr": 0.0} for mode in MODES}

    with SessionLocal() as db:
        for item in items:
            # 每条 query 只取一次候选，四种模式复用，避免重复调用 embedding。
            dense_ids = _dense_candidates(db, query=item["query"], user_id=USER_ID)
            lexical_ids = _lexical_candidates(db, query=item["query"], user_id=USER_ID)

            parts = []
            for mode in MODES:
                hits = _search(db, item["query"], dense_ids, lexical_ids, mode)
                rank = _hit_rank(hits, item["expect"])

                if rank is not None:
                    stats[mode]["hits"] += 1
                    stats[mode]["rr"] += 1.0 / rank
                parts.append(f"{mode}={rank or '-'}")

            print(f"{item['query']}  " + "  ".join(parts))

    total = len(items)
    print("\n=== 汇总 ===")
    rows = []
    for mode in MODES:
        recall = stats[mode]["hits"] / total
        mrr = stats[mode]["rr"] / total
        rows.append((mrr, recall, mode))

    for mrr, recall, mode in sorted(rows, reverse=True):
        print(f"{mode:14s} Recall@5={recall:.3f}  MRR={mrr:.3f}")


if __name__ == "__main__":
    main()