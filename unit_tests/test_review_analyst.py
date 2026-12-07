"""diff_analyst 节点测试：用假 agent 工厂，不构造真实模型、不访问网络。"""

import json

from langchain_core.messages import AIMessage

from app.review.agents.analyst import MAX_TOOL_CALLS, make_diff_analyst


class FakeAgent:
    def __init__(self, messages=None, error=None):
        self.messages = messages or []
        self.error = error
        self.payloads = []

    def invoke(self, payload):
        self.payloads.append(payload)
        if self.error is not None:
            raise self.error
        return {"messages": self.messages}


class FakeAgentFactory:
    def __init__(self, messages=None, error=None):
        self.messages = messages or []
        self.error = error
        self.calls = []
        self.agents = []

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        agent = FakeAgent(self.messages, self.error)
        self.agents.append(agent)
        return agent


def _facts() -> dict:
    return {
        "base": "a" * 40,
        "head": "b" * 40,
        "merge_base": "c" * 40,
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


def _state(**kw) -> dict:
    state = {"repo_path": ".", "change_facts": _facts()}
    state.update(kw)
    return state


def _messages(reply: str, tool_calls: int = 1) -> list:
    messages = []
    if tool_calls:
        messages.append(AIMessage(
            content="",
            tool_calls=[{
                "name": "git_diff",
                "args": {"path": "app/config.py"},
                "id": "call_1",
                "type": "tool_call",
            }],
        ))
    messages.append(AIMessage(content=reply))
    return messages


def test_ok_path_binds_model_tools_and_returns_summary():
    factory = FakeAgentFactory(_messages(json.dumps({
        "summary": "把超时从 10 调到 20。",
        "highlights": [{"file": "app/config.py", "line": 11, "note": "超时变长"}],
    })))
    model = object()
    node = make_diff_analyst(model, factory)

    out = node(_state())

    assert out["change_summary"]["status"] == "ok"
    assert out["change_summary"]["highlights"] == [
        {"file": "app/config.py", "line": 11, "note": "超时变长"},
    ]
    assert out["timeline"] == [{
        "node": "diff_analyst",
        "status": "ok",
        "tool_calls": 1,
        "tool_trace": [{"name": "git_diff", "args": {"path": "app/config.py"}}],
    }]

    call = factory.calls[0]
    assert call["model"] is model
    assert len(call["tools"]) == 2
    assert call["middleware"][0].run_limit == MAX_TOOL_CALLS  # noqa: SLF001

    prompt = factory.agents[0].payloads[0]["messages"][0]["content"]
    assert "app/config.py" in prompt and "timeout" in prompt


def test_highlights_are_filtered_against_facts():
    factory = FakeAgentFactory(_messages(json.dumps({
        "summary": "摘要",
        "highlights": [
            {"file": "app/config.py", "line": "abc", "note": "合法文件，行号非法"},
            {"file": "ghost.py", "line": 1, "note": "编造的文件"},
            {"file": "app/config.py", "line": 11, "note": "   "},
        ],
    })))

    out = make_diff_analyst(object(), factory)(_state())

    assert out["change_summary"]["highlights"] == [
        {"file": "app/config.py", "line": None, "note": "合法文件，行号非法"},
    ]


def test_json_inside_code_fence_is_parsed():
    factory = FakeAgentFactory(_messages(
        '```json\n{"summary": "摘要", "highlights": []}\n```'
    ))

    out = make_diff_analyst(object(), factory)(_state())

    assert out["change_summary"]["status"] == "ok"


def test_agent_error_falls_back_to_rule_summary():
    factory = FakeAgentFactory(error=RuntimeError("boom"))

    out = make_diff_analyst(object(), factory)(_state())

    assert out["change_summary"]["status"] == "failed"
    assert "本次变更涉及" in out["change_summary"]["summary"]
    assert "RuntimeError" in out["change_summary"]["error"]
    assert out["timeline"][0]["tool_calls"] == 0
    assert out["timeline"][0]["tool_trace"] == []


def test_none_model_skips_agent_explicitly():
    factory = FakeAgentFactory()

    out = make_diff_analyst(None, factory)(_state())

    assert out["change_summary"]["status"] == "failed"
    assert "已按 --no-llm 跳过模型" in out["change_summary"]["error"]
    assert factory.calls == []


def test_missing_repo_path_falls_back_without_building_agent():
    factory = FakeAgentFactory(_messages('{"summary": "摘要"}'))
    state = _state()
    del state["repo_path"]

    out = make_diff_analyst(object(), factory)(state)

    assert out["change_summary"]["status"] == "failed"
    assert "repo_path" in out["change_summary"]["error"]
    assert factory.calls == []


def test_malformed_output_falls_back():
    factory = FakeAgentFactory(_messages("这不是 JSON"))

    out = make_diff_analyst(object(), factory)(_state())

    assert out["change_summary"]["status"] == "failed"
    assert out["timeline"][0]["tool_calls"] == 1
    assert out["timeline"][0]["tool_trace"][0]["name"] == "git_diff"


def test_empty_summary_is_treated_as_failure():
    factory = FakeAgentFactory(_messages(json.dumps({"summary": "   ", "highlights": []})))

    out = make_diff_analyst(object(), factory)(_state())

    assert out["change_summary"]["status"] == "failed"