"""RAG 检索：dense + lexical → RRF → rerank → 父块扩展。

Phase D/F 链路：
- dense：pgvector cosine，取 DENSE_CANDIDATES 个子块；
- lexical：search_tsv @@ to_tsquery，ts_rank_cd 排序，取 LEXICAL_CANDIDATES 个子块；
- RRF(k=60) 融合两路排名；
- rerank：对前 RERANK_CANDIDATES 个子块重新打分，失败时回退 RRF；
- 按 parent_chunk_id 分组，每组取最高分子块，父块按分数展开；
- token 预算 3500：父块不截断，按分数完整加入，累计达到预算后停止
  （父块本身由 chunker 限制在 max_parent_tokens=1500，最多略超一个父块）。
"""

from __future__ import annotations

import logging
import re

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    and_,
    cast,
    func,
    or_,
    select,
)

from app.config import settings
from app.embeddings import EMBED_DIMS, get_embeddings
from app.models import Document, DocumentChunk
from app.rag.indexer import tokenize
from app.rag.reranker import RerankError, rerank
from app.rag.tokens import count_tokens

logger = logging.getLogger(__name__)

# --- 检索参数 ---
DENSE_CANDIDATES = 30
LEXICAL_CANDIDATES = 30
RERANK_CANDIDATES = 20
FUSION_TOP_N = 10
MAX_PARENTS = 5
TOKEN_BUDGET = 3500
RRF_K = 60

RAG_MIN_SCORE = 0.4
RAG_MAX_DISTANCE = 1.0 - RAG_MIN_SCORE  # 相似度 0.4 对应距离 0.6

# to_tsquery 有 & | ! ( ) : * 等语法字符；分词结果里只保留字母、数字、汉字。
_TSQUERY_TOKEN = re.compile(r"^[0-9A-Za-z一-鿿]+$")


def _acl_clause(user_id: int):
    """两路检索共用的权限过滤。"""
    return or_(
        DocumentChunk.scope == "global",
        and_(DocumentChunk.scope == "private", DocumentChunk.owner_id == user_id),
    )


def _dense_candidates(db, *, query: str, user_id: int) -> list[int]:
    """dense 路：embedding 余弦距离升序，返回子块 id 列表。

    实现要点：
    1. get_embeddings().embed_query(query) 得到查询向量；
    2. cast(..., Vector(EMBED_DIMS))，否则 psycopg 不知道按 vector 传；
    3. WHERE chunk_kind='child' AND ACL AND distance <= RAG_MAX_DISTANCE；
    4. ORDER BY distance，LIMIT DENSE_CANDIDATES。
    """
    vector_query = get_embeddings().embed_query(query)
    vector_query_param = cast(vector_query, Vector(EMBED_DIMS))
    distance = DocumentChunk.embedding.cosine_distance(vector_query_param)
    stmt=(
        select(DocumentChunk.id)
        .where(DocumentChunk.chunk_kind == "child")
        .where(_acl_clause(user_id))
        .where(distance <= RAG_MAX_DISTANCE)
        .order_by(distance)
        .limit(DENSE_CANDIDATES)
    )
    return [row[0] for row in db.execute(stmt)]




def _lexical_candidates(db, *, query: str, user_id: int) -> list[int]:
    """lexical 路：jieba → to_tsquery(OR) → ts_rank_cd 降序。

    实现要点：
    1. tokens = [t for t in tokenize(query).split() if _TSQUERY_TOKEN.match(t)]；
    2. 空列表直接返回 []（避免 to_tsquery 报错）；
    3. tsquery = func.to_tsquery("simple", " | ".join(tokens))；
    4. WHERE search_tsv @@ tsquery AND chunk_kind='child' AND ACL；
    5. ORDER BY ts_rank_cd(search_tsv, tsquery) DESC，LIMIT LEXICAL_CANDIDATES。
    """
    tokens=[t for t in tokenize(query).split() if _TSQUERY_TOKEN.match(t) ]
    if not tokens:
        return []

    tsquery = func.to_tsquery("simple"," | ".join(tokens))
    rank=func.ts_rank_cd(DocumentChunk.search_tsv,tsquery)

    stmt=(
        select(DocumentChunk.id)
        .where(DocumentChunk.search_tsv.op("@@")(tsquery))
        .where(DocumentChunk.chunk_kind == "child")
        .where(_acl_clause(user_id))
        .order_by(rank.desc())
        .limit(LEXICAL_CANDIDATES)
    )

    return [row[0] for row in db.execute(stmt)]

def _rrf_merge(
    dense_ids: list[int], lexical_ids: list[int], k: int = RRF_K
) -> list[tuple[int, float]]:
    """RRF 融合：score = Σ 1/(k + rank)，rank 从 1 开始。

    返回 [(chunk_id, score), ...]，按 score 降序；两路都命中的 id 分数相加。
    """
    scores: dict[int,float]={}
    for rank,chunk_id in enumerate(dense_ids,start=1):
        scores[chunk_id]=scores.get(chunk_id,0.0) + 1.0/ (k + rank)

    for rank,chunk_id in enumerate(lexical_ids,start=1):
        scores[chunk_id]=scores.get(chunk_id,0.0) + 1.0/(k + rank)

    return sorted(scores.items(), key=lambda item: item[1], reverse=True)


def _expand_parents(
    db, ranked_children: list[tuple[int, float]], *, user_id: int
) -> list[dict]:
    """把融合后的子块扩展到父块，按 token 预算组装结果。

    实现要点：
    1. 只取前 FUSION_TOP_N 个子块；
    2. 查子块行，按 parent_chunk_id 分组，每组保留最高分；
    3. 父块按组内最高分降序，最多 MAX_PARENTS 个；
    4. 父块不截断：按顺序完整加入并累加 count_tokens；
       累计已 >= TOKEN_BUDGET 就停止，最后一个父块可能略超；
    5. 返回字段：document_id/title/source/file_type/content/
       heading_path/page/page_end/locator（父块 meta）/score/
       matched_child（命中子块 id/content/page）。
    """
    top = ranked_children[:FUSION_TOP_N]
    if not top:
        return []

    # 1) 查命中的子块，拿 parent_chunk_id 和内容。
    child_rows = db.execute(
        select(
            DocumentChunk.id,
            DocumentChunk.parent_chunk_id,
            DocumentChunk.content,
            DocumentChunk.page,
        ).where(DocumentChunk.id.in_([cid for cid, _ in top]))
    ).all()
    child_info = {row.id: row for row in child_rows}

    # 2) 同一个父块只保留分数最高的子块。
    best_by_parent: dict[int, dict] = {}
    for child_id, score in top:
        row = child_info.get(child_id)
        if row is None or row.parent_chunk_id is None:
            continue
        current = best_by_parent.get(row.parent_chunk_id)
        if current is None or score > current["score"]:
            best_by_parent[row.parent_chunk_id] = {
                "score": score,
                "child_id": child_id,
                "child_content": row.content,
                "child_page": row.page,
            }

    if not best_by_parent:
        return []

    # 3) 查父块 + 文档元数据；ACL 再校验一次，防止脏数据。
    parent_rows = db.execute(
        select(
            DocumentChunk,
            Document.title,
            Document.source,
            Document.file_type,
            # 证据来源范围：global（团队规范）/ private（项目文档）。
            # 加 label 避免和 DocumentChunk.scope 的列名冲突。
            Document.scope.label("document_scope"),
        )
        .join(Document, Document.id == DocumentChunk.document_id)
        .where(DocumentChunk.id.in_(list(best_by_parent)))
        .where(_acl_clause(user_id))
    ).all()
    parent_by_id = {row.DocumentChunk.id: row for row in parent_rows}

    # 4) 按组内最高分降序，软预算组装：父块不截断，达到预算后停止。
    ordered = sorted(
        best_by_parent.items(), key=lambda item: item[1]["score"], reverse=True
    )

    results: list[dict] = []
    used_tokens = 0
    for parent_id, hit in ordered:
        if len(results) >= MAX_PARENTS or used_tokens >= TOKEN_BUDGET:
            break

        row = parent_by_id.get(parent_id)
        if row is None:
            continue

        parent = row.DocumentChunk
        results.append(
            {
                "document_id": parent.document_id,
                "title": row.title,
                "source": row.source,
                "file_type": row.file_type,
                "scope": row.document_scope,
                "content": parent.content,
                "locator": parent.meta or {},
                "heading_path": parent.heading_path or [],
                "page": parent.page,
                "page_end": (parent.meta or {}).get("page_end"),
                "score": hit["score"],
                "matched_child": {
                    "id": hit["child_id"],
                    "content": hit["child_content"],
                    "page": hit["child_page"],
                },
            }
        )
        used_tokens += count_tokens(parent.content)

    return results


def _rerank_children(
    db, query: str, ranked_children: list[tuple[int, float]]
) -> list[tuple[int, float]]:
    """对 RRF 候选做重排；rerank 不可用时原样返回，不阻断检索。"""
    top = ranked_children[:RERANK_CANDIDATES]
    if not top:
        return []

    ids = [child_id for child_id, _ in top]
    rows = db.execute(
        select(DocumentChunk.id, DocumentChunk.content).where(
            DocumentChunk.id.in_(ids)
        )
    ).all()
    content_by_id = {row.id: row.content for row in rows}

    # 过滤掉查不到内容的脏 id，保证 rerank 下标与 ordered_ids 对齐。
    ordered_ids = [child_id for child_id in ids if child_id in content_by_id]
    documents = [content_by_id[child_id] for child_id in ordered_ids]

    try:
        scored = rerank(query, documents)
    except RerankError as exc:
        logger.warning("rerank 失败，回退 RRF：%s", exc)
        return top

    return [(ordered_ids[index], score) for index, score in scored]


def search_knowledge(db, *, query: str, user_id: int) -> list[dict]:
    """hybrid 检索入口：dense + lexical → RRF → rerank → 父块扩展。"""
    dense_ids = _dense_candidates(db, query=query, user_id=user_id)
    lexical_ids = _lexical_candidates(db, query=query, user_id=user_id)
    ranked = _rrf_merge(dense_ids, lexical_ids)

    if settings.rag_rerank_enabled:
        ranked = _rerank_children(db, query, ranked)

    return _expand_parents(db, ranked, user_id=user_id)