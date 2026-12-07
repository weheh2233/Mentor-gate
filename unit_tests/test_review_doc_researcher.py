"""doc_researcher 节点测试：假 agent 工厂 + 假 searcher，不碰 DB/网络。"""

import json
from contextlib import contextmanager
from types import SimpleNamespace

from langchain_core.messages import AIMessage

from app.review.workflow.context import ReviewContext
from app.review.agents.doc_researcher import DOC_SYSTEM_PROMPT, make_doc_researcher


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
    }


def _facts(**kw) -> dict:
    data = {
        "files": [{"path": "app/config.py", "status": "modified", "language": "python"}],
        "config_keys": [{
            "file": "app/config.py", "key": "timeout", "line": 1,
            "old_value": "1", "new_value": "2",
        }],
        "migrations": [],
        "dependencies": [{
            "file": "requirements.txt", "name": "httpx",
            "old_version": "==1", "new_version": "==2",
        }],
        "tests_touched": [],
        "symbols": [],
        "totals": {"files": 1, "additions": 1, "deletions": 1, "binary_files": 0},
    }
    data.update(kw)
    return data


class FakeAgent:
    def __init__(self, tools, reply, tool_calls):
        self.tools = tools
        self.reply = reply
        self.tool_calls = tool_calls
        self.payloads = []

    def invoke(self, payload):
        self.payloads.append(payload)
        for call in self.tool_calls:
            self.tools[0].invoke(call)
        return {"messages": [AIMessage(content=self.reply)]}


class FakeAgentFactory:
    def __init__(self, reply: str, tool_calls: list[dict] | None = None):
        self.reply = reply
        self.tool_calls = tool_calls or []
        self.kwargs = []
        self.agent = None

    def __call__(self, **kwargs):
        self.kwargs.append(kwargs)
        self.agent = FakeAgent(kwargs["tools"], self.reply, self.tool_calls)
        return self.agent


def _runtime(user_id: int = 7):
    return SimpleNamespace(context=ReviewContext(user_id=user_id))


def test_no_entities_returns_empty_without_agent():
    factory = FakeAgentFactory('{"findings": [], "missing": []}')
    node = make_doc_researcher(object(), agent_factory=factory)

    out = node({"change_facts": _facts(
        files=[], config_keys=[], dependencies=[],
    )}, _runtime())

    assert out["doc_status"] == "empty"
    assert out["timeline"][0]["mode"] == "skip"
    assert factory.kwargs == []


def test_agent_rewrites_query_and_uses_later_evidence():
    seen_user_ids = []

    def searcher(db, *, query, user_id):
        seen_user_ids.append(user_id)
        if "timeout" in query or "超时" in query:
            return [_hit(doc_id=1, heading=("配置", "超时"), page=3)]
        return [_hit(doc_id=2, heading=("配置", "上传"), page=9)]

    factory = FakeAgentFactory(
        json.dumps({
            "findings": [{
                "entity": "config:timeout",
                "evidence_ids": ["e2"],
                "reason": "文档写了上限",
            }],
            "missing": ["dependency:httpx"],
        }),
        tool_calls=[
            {"query": "timeout 超时配置", "entity": "config:timeout"},
            {"query": "上传大小上限 配置", "entity": "config:timeout"},
        ],
    )
    node = make_doc_researcher(
        object(), agent_factory=factory, searcher=searcher,
        session_factory=_session,
    )

    out = node({"change_facts": _facts()}, _runtime(7))

    assert out["doc_status"] == "ok"
    assert out["doc_findings"][0]["page"] == 9  # 来自第二次检索
    assert out["doc_missing"] == ["dependency:httpx"]
    assert out["timeline"][0]["mode"] == "agent"
    assert out["timeline"][0]["queries"] == [
        "timeout 超时配置", "上传大小上限 配置",
    ]
    assert seen_user_ids == [7, 7]

    call = factory.kwargs[0]
    assert call["system_prompt"] == DOC_SYSTEM_PROMPT
    assert len(call["tools"]) == 1
    prompt = factory.agent.payloads[0]["messages"][0]["content"]
    assert "config:timeout" in prompt
    assert "待查实体" in prompt


def test_fabricated_evidence_id_is_dropped():
    def searcher(db, *, query, user_id):
        return [_hit()]

    factory = FakeAgentFactory(
        json.dumps({
            "findings": [{
                "entity": "config:timeout",
                "evidence_ids": ["e999", "e1"],
            }],
            "missing": [],
        }),
        tool_calls=[{"query": "timeout", "entity": "config:timeout"}],
    )
    node = make_doc_researcher(
        object(), agent_factory=factory, searcher=searcher,
        session_factory=_session,
    )

    out = node({"change_facts": _facts()}, _runtime())

    assert len(out["doc_findings"]) == 1
    assert out["doc_findings"][0]["id"] == "doc-1"


def test_model_none_uses_fallback_and_marks_missing():
    def searcher(db, *, query, user_id):
        return [_hit()] if "timeout" in query else []

    node = make_doc_researcher(
        None, searcher=searcher, session_factory=_session,
    )

    out = node({"change_facts": _facts()}, _runtime(0))

    assert out["doc_status"] == "ok"
    assert [c["entity"] for c in out["doc_findings"]] == ["config:timeout"]
    assert out["doc_missing"] == ["dependency:httpx"]
    assert out["timeline"][0]["mode"] == "fallback"


def test_searcher_error_degrades_without_raising():
    def searcher(db, *, query, user_id):
        raise RuntimeError("db down")

    node = make_doc_researcher(
        None, searcher=searcher, session_factory=_session,
    )

    out = node({"change_facts": _facts()}, _runtime())

    assert out["doc_status"] == "failed"
    assert out["doc_findings"] == []
    assert "RuntimeError" in out["timeline"][0]["error"]