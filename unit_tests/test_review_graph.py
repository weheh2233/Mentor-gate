"""最小审查图测试：假 agent 工厂 + 手写 facts，不碰 git / 真实 API。"""

import json

from langchain_core.messages import AIMessage

from app.review.workflow.context import ReviewContext
from app.review.workflow.graph import build_review_graph


class FakeAgent:
    def __init__(self, messages=None, error=None):
        self.messages = messages or []
        self.error = error

    def invoke(self, payload):
        if self.error is not None:
            raise self.error
        return {"messages": self.messages}


class FakeAgentFactory:
    def __init__(self, messages=None, error=None):
        self.messages = messages or []
        self.error = error

    def __call__(self, **kwargs):
        return FakeAgent(self.messages, self.error)


def _facts() -> dict:
    return {
        "base": "a" * 40,
        "head": "b" * 40,
        "files": [{
            "path": "app/config.py", "status": "modified", "language": "python",
            "additions": 1, "deletions": 1, "is_binary": False,
            "is_lockfile": False, "old_path": None,
        }],
        "symbols": [],
        "config_keys": [{
            "file": "app/config.py", "key": "timeout", "line": 11,
            "old_value": "10", "new_value": "20",
        }],
        "migrations": [],
        "dependencies": [],
        "tests_touched": [],
        "gaps": [],
        "totals": {"files": 1, "additions": 1, "deletions": 1, "binary_files": 0},
        "schema_version": 1,
    }


def _state() -> dict:
    return {"repo_path": ".", "change_facts": _facts()}


def _fake_doc_node(state, runtime):
    return {
        "doc_findings": [],
        "doc_missing": [],
        "doc_status": "empty",
        "timeline": [{"node": "doc_researcher", "status": "empty", "mode": "skip"}],
    }


def test_happy_path_runs_nodes_in_order():
    factory = FakeAgentFactory([
        AIMessage(content=json.dumps({"summary": "改了超时", "highlights": []})),
    ])

    result = build_review_graph(
        object(),
        agent_factory=factory,
        doc_researcher_node=_fake_doc_node,
    ).invoke(_state(), context=ReviewContext())

    assert result["checks_to_run"] == [
        "config", "api", "migration", "test", "dependency",
    ]
    assert result["change_summary"]["status"] == "ok"
    assert result["report_md"].startswith("# 发布风险审查报告")
    assert result["report_json"]["schema_version"] == 1
    # 并行分支的完成顺序不保证，只断言首尾和节点集合
    nodes = [t["node"] for t in result["timeline"]]
    assert nodes[0] == "scope"
    assert nodes[-1] == "report_writer"
    assert set(nodes) == {
        "scope", "diff_analyst", "doc_researcher",
        "deterministic_checks", "report_writer",
    }
    assert result["doc_status"] == "empty"
    assert result["change_facts"]["files"][0]["path"] == "app/config.py"
    assert {c["kind"]: c["status"] for c in result["checks"]} == {
        "config": "unknown",
        "api": "pass",
        "migration": "pass",
        "test": "fail",
        "dependency": "pass",
    }


def test_agent_error_does_not_abort_graph():
    factory = FakeAgentFactory(error=RuntimeError("boom"))

    result = build_review_graph(
        object(),
        agent_factory=factory,
        doc_researcher_node=_fake_doc_node,
    ).invoke(_state(), context=ReviewContext())

    assert result["change_summary"]["status"] == "failed"
    assert "# 发布风险审查报告" in result["report_md"]
    assert result["report_json"]["degraded"] is True
    nodes = [t["node"] for t in result["timeline"]]
    assert nodes[0] == "scope"
    assert nodes[-1] == "report_writer"
    assert "deterministic_checks" in nodes


def test_none_model_degrades_but_graph_completes():
    result = build_review_graph(
        None, doc_researcher_node=_fake_doc_node,
    ).invoke(_state(), context=ReviewContext())

    assert result["change_summary"]["status"] == "failed"
    assert "已按 --no-llm 跳过模型" in result["change_summary"]["error"]
    assert result["report_md"]