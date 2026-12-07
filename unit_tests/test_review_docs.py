"""文档检索 agent 的确定性支撑测试：假 searcher + 假 session。"""

import json
from contextlib import contextmanager

from app.review.agents.doc_search import (
    EvidenceStore,
    build_entities,
    fallback_findings,
    make_search_docs_tool,
    resolve_findings,
)


@contextmanager
def _session():
    yield None


def _hit(doc_id=1, heading=("部署", "回滚"), page=12, content="回滚步骤："):
    return {
        "document_id": doc_id,
        "title": "部署手册",
        "heading_path": list(heading),
        "page": page,
        "page_end": page,
        "score": 0.9,
        "content": content,
        "scope": "private",
    }


def _facts(**kw) -> dict:
    data = {"files": [], "config_keys": [], "migrations": [], "dependencies": []}
    data.update(kw)
    return data


def test_build_entities_covers_all_kinds_in_order():
    entities = build_entities(_facts(
        config_keys=[{"file": "app/config.py", "key": "timeout", "line": 1}],
        files=[{"path": "app/routers/chat.py", "status": "modified"}],
        migrations=[{"file": "alembic/versions/x.py"}],
        dependencies=[{"file": "requirements.txt", "name": "httpx"}],
    ))

    assert [e["entity"] for e in entities] == [
        "config:timeout",
        "api:app/routers/chat.py",
        "migration",
        "dependency:httpx",
    ]
    assert "timeout" in entities[0]["query"]


def test_build_entities_normalizes_config_key_case():
    entities = build_entities(_facts(config_keys=[
        {"file": ".env.example", "key": "RAG_RERANK_ENABLED", "line": 1},
        {"file": "app/config.py", "key": "rag_rerank_enabled", "line": 2},
    ]))

    assert [e["entity"] for e in entities] == ["config:rag_rerank_enabled"]


def test_store_dedups_same_locator():
    store = EvidenceStore()

    first = store.add(_hit(), query="q1", entity="config:timeout")
    second = store.add(_hit(), query="q2", entity="config:timeout")

    assert first == second == "e1"
    assert len(store.hits) == 1


def test_search_tool_returns_evidence_ids_and_passes_user_id():
    store = EvidenceStore()
    seen = {}

    def searcher(db, *, query, user_id):
        seen["query"] = query
        seen["user_id"] = user_id
        return [_hit()]

    tool = make_search_docs_tool(
        searcher=searcher, session_factory=_session,
        user_id=7, store=store,
    )

    payload = json.loads(tool.invoke({
        "query": "配置项 timeout 的说明", "entity": "config:timeout",
    }))

    assert payload[0]["evidence_id"] == "e1"
    assert payload[0]["title"] == "部署手册"
    assert seen == {"query": "配置项 timeout 的说明", "user_id": 7}


def test_resolve_findings_drops_fabricated_ids_and_disallowed_entities():
    store = EvidenceStore()
    eid = store.add(_hit(), query="q", entity="config:timeout")

    raw = {
        "findings": [
            {"entity": "config:timeout", "evidence_ids": [eid, "e999"]},
            {"entity": "ghost", "evidence_ids": ["e2"]},
        ],
        "missing": ["config:other", "ghost"],
    }
    cards, missing = resolve_findings(
        raw, store, {"config:timeout", "config:other"},
    )

    assert [c["entity"] for c in cards] == ["config:timeout"]
    assert cards[0]["id"] == "doc-1"
    assert cards[0]["title"] == "部署手册"
    assert cards[0]["scope"] == "private"
    assert missing == ["config:other"]


def test_resolve_allows_same_chunk_for_different_entities():
    store = EvidenceStore()
    eid = store.add(_hit(), query="q", entity="config:a")

    cards, missing = resolve_findings(
        {"findings": [
            {"entity": "config:a", "evidence_ids": [eid]},
            {"entity": "config:b", "evidence_ids": [eid]},
        ]},
        store, {"config:a", "config:b"},
    )

    assert [c["entity"] for c in cards] == ["config:a", "config:b"]
    assert missing == []


def test_resolve_dedups_same_entity_same_chunk():
    store = EvidenceStore()
    eid = store.add(_hit(), query="q", entity="config:a")

    cards, _ = resolve_findings(
        {"findings": [
            {"entity": "config:a", "evidence_ids": [eid, eid]},
        ]},
        store, {"config:a"},
    )

    assert len(cards) == 1


def test_resolve_findings_truncates_content():
    store = EvidenceStore()
    eid = store.add(_hit(content="x" * 2000), query="q", entity="config:timeout")

    cards, _ = resolve_findings(
        {"findings": [{"entity": "config:timeout", "evidence_ids": [eid]}]},
        store, {"config:timeout"},
    )

    assert len(cards[0]["content"]) == 1200


def test_fallback_marks_entities_without_hits_as_missing():
    def searcher(db, *, query, user_id):
        return [_hit()] if "timeout" in query else []

    entities = [
        {"entity": "config:timeout", "query": "配置项 timeout 的说明"},
        {"entity": "dependency:foo", "query": "foo 版本兼容性"},
    ]

    cards, missing, store = fallback_findings(
        entities, searcher=searcher, session_factory=_session, user_id=0,
    )

    assert [c["entity"] for c in cards] == ["config:timeout"]
    assert missing == ["dependency:foo"]
    assert store.queries == ["配置项 timeout 的说明", "foo 版本兼容性"]