"""多 Agent 新增 SSE 事件的构造器。

只负责拼 dict，不负责发送；发送仍走现有生产者队列 + stream_events。
前端 stream.ts 会忽略未知 type，因此新增事件向后兼容。
"""

from __future__ import annotations

from typing import Any, Literal

AgentStatus = Literal["start", "end"]


def agent_event(agent: str, status: AgentStatus, summary: str | None = None) -> dict[str, Any]:
    """agent 生命周期事件：某个 agent 开始或结束。"""
    payload: dict[str, Any] = {"type": "agent", "agent": agent, "status": status}
    if summary:
        payload["summary"] = summary
    return payload


def citations_event(items: list[dict[str, Any]]) -> dict[str, Any]:
    """引用事件：文档标题+页码、或代码路径+行号。"""
    return {"type": "citations", "items": items}


def plan_event(steps: list[dict[str, Any]]) -> dict[str, Any]:
    """学习规划事件。"""
    return {"type": "plan", "steps": steps}