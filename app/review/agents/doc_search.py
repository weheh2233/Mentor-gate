"""文档检索 Agent 的确定性支撑。

- build_entities: 从变更事实生成实体和种子 query（也用于降级检索）；
- EvidenceStore: 记录工具检索结果，给模型发 evidence_id，内容留在本地；
- make_search_docs_tool: 绑定本次审查的 RAG 工具；
- resolve_findings: 把 agent 输出的 evidence_ids 解析成 EvidenceCard；
- fallback_findings: 模型不可用时的一次性检索降级。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from langchain_core.tools import tool

from app.review.paths import is_api_file
from app.review.types import EvidenceCard

MAX_ENTITIES = 8
# 每个实体最多 2 条证据；实体多时 10 张会挤掉后面的实体，留足 8×2 的空间。
MAX_CARDS = 20
PER_QUERY = 2
CONTENT_LIMIT = 1200
SNIPPET_LIMIT = 300


@dataclass
class EvidenceStore:
    """本次节点调用内的证据账本。"""

    hits: dict[str, dict[str, Any]] = field(default_factory=dict)
    queries: list[str] = field(default_factory=list)
    _by_locator: dict[tuple[Any, ...], str] = field(default_factory=dict)

    def add(self, hit: dict, *, query: str, entity: str) -> str:
        """同一个父块被多个 query 命中时复用 evidence_id。"""
        locator = (
            hit.get("document_id"),
            tuple(hit.get("heading_path") or []),
            hit.get("page"),
        )
        existing = self._by_locator.get(locator)
        if existing is not None:
            return existing
        eid = f"e{len(self.hits) + 1}"
        self.hits[eid] = {"hit": hit, "query": query, "entity": entity}
        self._by_locator[locator] = eid
        return eid


def build_entities(facts: dict[str, Any]) -> list[dict[str, str]]:
    """从变更事实生成 (entity, 种子 query)，顺序固定、可去重、有上限。"""
    entities: list[dict[str, str]] = []
    seen: set[str] = set()

    def add(entity: str, query: str) -> None:
        if entity in seen:
            return
        seen.add(entity)
        entities.append({"entity": entity, "query": query})

    for c in (facts.get("config_keys") or [])[:5]:
        # .env 里是 RAG_RERANK_ENABLED，代码里是 rag_rerank_enabled；
        # 归一成小写，避免同一配置被当成两个实体。
        key = c["key"].lower()
        add(f"config:{key}", f"配置项 {key} 的说明、默认值与部署要求")

    api_files = [
        f["path"] for f in (facts.get("files") or [])
        if is_api_file(f["path"])
    ][:3]
    for path in api_files:
        add(f"api:{path}", f"接口 {Path(path).stem} 的约定、错误码与鉴权要求")

    if facts.get("migrations"):
        add("migration", "数据库迁移的回滚步骤与部署注意事项")

    for d in (facts.get("dependencies") or [])[:5]:
        add(f"dependency:{d['name']}", f"{d['name']} 版本升级的兼容性说明")

    return entities[:MAX_ENTITIES]


def make_search_docs_tool(
    *,
    searcher: Callable[..., list[dict]],
    session_factory: Callable[[], Any],
    user_id: int,
    store: EvidenceStore,
):
    """构建绑定本次审查的 search_docs 工具。

    工具只返回摘要和 evidence_id；完整内容留在 store，
    模型无法篡改页码、标题或正文。
    """

    @tool
    def search_docs(query: str, entity: str = "") -> str:
        """在知识库中检索规范/部署/架构文档。

        每次返回带 evidence_id 的命中摘要。最终回答只能引用这些 id；
        entity 填本次检索想支撑的变更实体，例如 config:timeout。
        """
        store.queries.append(query)
        try:
            with session_factory() as db:
                hits = searcher(db, query=query, user_id=user_id)
        except Exception as exc:  # 工具错误回给模型，让它换 query 重试
            return f"错误：{exc}"

        payload = []
        for hit in (hits or [])[:PER_QUERY]:
            eid = store.add(hit, query=query, entity=entity)
            payload.append({
                "evidence_id": eid,
                "title": hit.get("title"),
                "heading_path": hit.get("heading_path") or [],
                "page": hit.get("page"),
                "page_end": hit.get("page_end"),
                "score": hit.get("score"),
                "snippet": (hit.get("content") or "")[:SNIPPET_LIMIT],
            })
        return json.dumps(payload, ensure_ascii=False)

    return search_docs


def _locator(hit: dict) -> tuple[Any, ...]:
    return (
        hit.get("document_id"),
        tuple(hit.get("heading_path") or []),
        hit.get("page"),
    )


def _to_card(hit: dict, *, entity: str, query: str, index: int) -> dict[str, Any]:
    # 先构造 EvidenceCard：字段拼错/漏传在构造时就能发现；
    # 进 state 前再转成普通 dict。
    card = EvidenceCard(
        id=f"doc-{index}",
        source="doc",
        scope=hit.get("scope") or "unknown",
        entity=entity,
        query=query,
        document_id=hit.get("document_id"),
        title=hit.get("title"),
        heading_path=tuple(hit.get("heading_path") or []),
        page=hit.get("page"),
        page_end=hit.get("page_end"),
        content=(hit.get("content") or "")[:CONTENT_LIMIT],
        score=hit.get("score"),
    )
    data = asdict(card)
    data["heading_path"] = list(card.heading_path)
    return data


def resolve_findings(
    raw: dict[str, Any],
    store: EvidenceStore,
    allowed_entities: set[str],
) -> tuple[list[dict[str, Any]], list[str]]:
    """把 agent 的 evidence_ids 回查成证据卡；编造的 id 直接丢弃。"""
    cards: list[dict[str, Any]] = []
    missing: set[str] = set()
    # 去重按 (entity, locator)：同一块文档可以支撑多个实体，
    # 但同一实体不能重复生成多张相同的卡。
    seen_cards: set[tuple[str, tuple[Any, ...]]] = set()

    items = raw.get("findings") if isinstance(raw, dict) else []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        entity = item.get("entity")
        if entity not in allowed_entities:
            continue

        got_evidence = False
        for eid in item.get("evidence_ids") or []:
            entry = store.hits.get(eid)
            if entry is None:  # 模型编造的 id
                continue
            hit = entry["hit"]
            key = (entity, _locator(hit))
            if key in seen_cards:  # 同一实体已经引用过这块文档
                got_evidence = True
                continue
            seen_cards.add(key)
            cards.append(_to_card(
                hit, entity=entity, query=entry["query"], index=len(cards) + 1,
            ))
            got_evidence = True
            if len(cards) >= MAX_CARDS:
                break

        if not got_evidence:
            missing.add(entity)
        if len(cards) >= MAX_CARDS:
            break

    for entity in (raw.get("missing") if isinstance(raw, dict) else []) or []:
        if entity in allowed_entities:
            missing.add(entity)

    return cards, sorted(missing)


def fallback_findings(
    entities: list[dict[str, str]],
    *,
    searcher: Callable[..., list[dict]],
    session_factory: Callable[[], Any],
    user_id: int,
) -> tuple[list[dict[str, Any]], list[str], EvidenceStore]:
    """模型不可用时的一次性检索：每个实体查一次，不再改写。"""
    store = EvidenceStore()
    findings = []
    for item in entities:
        store.queries.append(item["query"])
        with session_factory() as db:
            hits = searcher(db, query=item["query"], user_id=user_id)
        ids = [
            store.add(hit, query=item["query"], entity=item["entity"])
            for hit in (hits or [])[:PER_QUERY]
        ]
        findings.append({"entity": item["entity"], "evidence_ids": ids})

    allowed = {item["entity"] for item in entities}
    cards, missing = resolve_findings(
        {"findings": findings, "missing": []}, store, allowed,
    )
    return cards, missing, store