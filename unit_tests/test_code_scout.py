"""CodeScout 解析与节点单测：不调真实模型、不连数据库。"""

import json

from langchain_core.messages import AIMessage, HumanMessage

from app.agents.code_scout import (
    _question_from_state,
    make_code_scout_node,
    parse_findings,
)


# ---------------------------------------------------------------------------
# parse_findings
# ---------------------------------------------------------------------------
def test_parse_findings_plain_json():
    raw = '[{"file":"app/api.py","line":3,"snippet":"def chat_stream():","note":"定义"}]'
    assert parse_findings(raw) == [
        {"file": "app/api.py", "line": 3, "snippet": "def chat_stream():", "note": "定义"}
    ]


def test_parse_findings_strips_fence_and_surrounding_text():
    raw = (
        "下面是结果：\n```json\n"
        '[{"file":"app/","line":0,"snippet":"app/","note":"目录"}]\n'
        "```\n以上。"
    )
    findings = parse_findings(raw)
    assert findings[0]["file"] == "app/"
    assert findings[0]["line"] == 0


def test_parse_findings_invalid_json_returns_empty():
    assert parse_findings("模型没有输出 JSON") == []


def test_parse_findings_drops_invalid_items():
    raw = json.dumps(
        [
            {"file": "ok.py", "line": 1, "snippet": "x", "note": "ok"},
            {"file": "bool.py", "line": True, "snippet": "x", "note": "bool 不是 int"},
            {"file": 1, "line": 1, "snippet": "x", "note": "file 不是 str"},
            "not a dict",
        ]
    )
    findings = parse_findings(raw)
    assert len(findings) == 1
    assert findings[0]["file"] == "ok.py"


def test_parse_findings_truncates_long_snippet():
    raw = json.dumps([{"file": "a.py", "line": 1, "snippet": "x" * 300, "note": "n"}])
    assert len(parse_findings(raw)[0]["snippet"]) == 200


# ---------------------------------------------------------------------------
# _question_from_state
# ---------------------------------------------------------------------------
def test_question_prefers_handoff_query():
    state = {
        "handoff_query": "转交的问题",
        "messages": [HumanMessage(content="原始问题")],
    }
    assert _question_from_state(state) == "转交的问题"


def test_question_uses_last_human_message():
    state = {
        "messages": [
            HumanMessage(content="旧问题"),
            AIMessage(content="旧回答"),
            HumanMessage(content="新问题"),
        ]
    }
    assert _question_from_state(state) == "新问题"


def test_question_empty_when_no_messages():
    assert _question_from_state({"messages": []}) == ""


# ---------------------------------------------------------------------------
# make_code_scout_node
# ---------------------------------------------------------------------------
class FakeAgent:
    def __init__(self, content: str):
        self.content = content
        self.calls: list[dict] = []

    async def ainvoke(self, payload, config=None, **kwargs):
        self.calls.append(payload)
        return {"messages": [AIMessage(content=self.content)]}


class BoobyAgent:
    async def ainvoke(self, *args, **kwargs):
        raise AssertionError("没有问题时不应调用 agent")


async def test_node_writes_findings_and_never_messages():
    agent = FakeAgent(
        '[{"file":"app/api.py","line":3,"snippet":"def chat_stream():","note":"定义"}]'
    )
    node = make_code_scout_node(agent)
    out = await node({"messages": [HumanMessage(content="chat_stream 在哪定义")]})

    assert out["code_findings"][0]["file"] == "app/api.py"
    assert out["current_agent"] == "code_scout"
    assert "messages" not in out
    assert agent.calls[0]["messages"][0]["content"] == "chat_stream 在哪定义"


async def test_node_uses_handoff_query():
    agent = FakeAgent("[]")
    node = make_code_scout_node(agent)
    await node(
        {"handoff_query": "转交的问题", "messages": [HumanMessage(content="原始问题")]}
    )
    assert agent.calls[0]["messages"][0]["content"] == "转交的问题"


async def test_node_skips_agent_when_no_question():
    node = make_code_scout_node(BoobyAgent())
    out = await node({"messages": []})
    assert out["code_findings"] == []
    assert "messages" not in out


async def test_node_handles_garbage_output():
    node = make_code_scout_node(FakeAgent("模型胡言乱语"))
    out = await node({"messages": [HumanMessage(content="q")]})
    assert out["code_findings"] == []