"""Phase C：子块索引前的文本处理与 embedding 缓存。

边界：
- 本模块只负责「块 → search_text / embedding」，不负责解析、切块和落库；
- pipeline 负责把结果写回 DocumentChunk；
- Phase D 的查询侧复用 tokenize()，保证索引期和查询期分词一致。

标有 NotImplementedError 的函数是 Phase C 的核心，由用户实现。
"""

from __future__ import annotations

import hashlib
import unicodedata
from collections.abc import Iterable, Sequence
from functools import lru_cache

import jieba
from sqlalchemy.orm import Session

from app.embeddings import EMBED_BATCH_SIZE, get_embeddings
from app.models import EmbeddingCache

# 分词策略变化时改这个版本号，并在文档里记录；它解释“为什么需要 reindex”。
TOKENIZER_VERSION = "jieba-cut_for_search-v1"

# 中文停用词 + 高频虚词。可随时间调整；调整后需要 reindex 重算 search_text。
STOPWORDS = frozenset(
    {
        '的', '了', '是', '在', '和', '与', '及', '或', '也', '都', '就', '而', '被', '把', '对', '从', '向', '到',
        '为', '以', '于', '着', '这', '那', '有', '个', '上', '下', '中', '里', '吗', '呢', '啊', '我', '人',
        '一', '一个', '很', '说', '要', '去', '你', '会', '看', '好', '自己', '之', '其', '并', '等'
    }
)

@lru_cache(maxsize=1)
def _ensure_jieba() -> None:
    """惰性初始化 jieba 词典，仅首次真正执行。

    jieba.initialize() 本身幂等；这里用 lru_cache 是为了让后续调用的
    成本降到一次缓存查找，避免每次进 to_tsvector_text 都写 if 判断。
    """
    jieba.initialize()

def _is_meaningful(token: str) -> bool:
    """token 是否应保留：非纯空白、非纯标点/符号、非停用词。"""
    if not token:                       # 空串
        return False
    if token.isspace():                 # 纯空白
        return False
    # 至少含一个字母或数字（中文也算 alnum），否则视为纯标点/符号
    if not any(ch.isalnum() for ch in token):
        return False
    # 停用词（统一小写比较）
    return token.lower() not in STOPWORDS


def tokenize(text: str) -> str:
    """把正文转成适合 tsvector 的空格分隔词串。索引期与查询期必须共用。

    实现要求：
    1. 先做 NFKC 归一化，统一全角/半角；
    2. 用 jieba.cut_for_search 切词（召回优先）；
    3. 丢弃纯空白、纯标点、停用词；
    4. 用单个空格连接；空输入返回空串。

    注意：to_tsvector('simple', ...) 会统一小写，英文大小写无需在这里处理。
    """
    if not text:
        return ""

    _ensure_jieba()
    text=unicodedata.normalize("NFKC",text)
    tokens=[]
    for tok in jieba.cut_for_search(text):
        tok=tok.strip()
        if _is_meaningful(tok):
            tokens.append(tok)
    return " ".join(tokens)


def embedding_input(chunk) -> str:
    """向量化输入 = 标题路径 + 正文；存库的 content 不受影响。

    与 pipeline 旧实现保持一致：标题用 " > " 连接后换行接正文。
    这段文本同时是 embedding 缓存 key 的来源。
    """
    if chunk.heading_path:
        return " > ".join(chunk.heading_path) + "\n" + chunk.content
    return chunk.content


def cache_key(embedding_text: str, model: str) -> str:
    """embedding 缓存 key：sha256(model + "\\n" + embedding_text)。

    必须包含模型名：换模型后旧向量不可复用。
    不要用 chunk.content_hash：同一正文在不同标题下向量不同。
    """
    raw = f"{model}\n{embedding_text}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return digest


def fetch_cached(db: Session, keys: Sequence[str]) -> dict[str, list[float]]:
    """按 key 批量查 embedding_cache，返回 {key: vector}。

    实现建议：一次 IN 查询，避免逐条 round-trip。
    """
    if not keys:
        return {}

    rows=(
        db.query(EmbeddingCache.text_hash,EmbeddingCache.embedding)
        .filter(EmbeddingCache.text_hash.in_(keys))
        .all()
    )

    # 按顺序解包，最直观
    result: dict[str, list[float]] = {}
    for text_hash, embedding in rows:
        result[text_hash] = list(embedding)
    return result


def store_cached(
    db: Session, model: str, items: Iterable[tuple[str, list[float]]]
) -> None:
    """把新算出的向量写回 embedding_cache；重复 key 覆盖（upsert）。

    注意：这里只 add/flush，不 commit；事务边界由调用方（pipeline）决定。
    """
    for text_hash,vector in items:
        row =db.get(EmbeddingCache,text_hash)
        if row is None:
            db.add(
                EmbeddingCache(text_hash=text_hash,
                               model=model,
                               dims=len(vector),
                               embedding=vector,
                               )
            )
        else:
            row.model=model
            row.dims=len(vector)
            row.embedding=vector
    db.flush()  # 只写不提交，事务边界由 pipeline 决定


def embed_children(db: Session, children: Sequence) -> list[list[float]]:
    """给子块算 embedding，带缓存。返回值顺序必须与 children 一致。

    流程：
    1. 对每个子块算 embedding_input，再算 cache_key；
    2. fetch_cached 批量取命中项；
    3. 只对 miss 的文本调用
       get_embeddings().embed_documents(..., chunk_size=EMBED_BATCH_SIZE)；
    4. store_cached 写回 miss 的结果；
    5. 按 children 原顺序组装返回值。

    db 只用于缓存表读写；embedding API 调用不要放进 DB 长期事务里。
    """
    model=get_embeddings().model
    texts=[embedding_input(child) for child in children]
    keys=[cache_key(text,model) for text in texts]

    cached=fetch_cached(db,keys)

    # 相同 key 只保留一份，避免重复调用 API
    missing: dict[str, str] = {}
    for text, key in zip(texts, keys):
        if key not in cached:
            missing[key] = text

    if missing:
        missing_keys= list(missing)
        missing_texts= [missing[key] for key in missing_keys]

        vectors = get_embeddings().embed_documents(
            missing_texts,chunk_size=EMBED_BATCH_SIZE
        )
        store_cached(db,model,zip(missing_keys,vectors))

        for key, vector in zip(missing_keys, vectors):
            cached[key] = vector

        # 必须按 children 原顺序返回，不能按 dict 顺序
    return [cached[key] for key in keys]




