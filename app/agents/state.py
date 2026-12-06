"""多 Agent 图的共享状态。

约定：
- 所有字段可选（total=False）。旧会话 checkpoint 只有 messages，新字段缺失时
  按空值处理，不需要数据库迁移。
- 只有 Mentor 和 API 写 messages；专家节点只写各自 findings，避免并行分支
  同时改 messages 引起合并冲突。
- 每轮开始时由 API 覆盖本轮字段，避免上一轮的证据/草稿泄漏到下一轮。
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, Literal, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages

# 本轮路由标签，供条件边分发。
Route = Literal["plan", "chat", "doc", "code", "both"]


class AgentState(TypedDict, total=False):
    # 对话消息，按追加 reducer 合并。
    messages: Annotated[list[AnyMessage], add_messages]
    # 路由结果与理由（理由用于调试和评估，不展示给用户）。
    route: Route
    route_reason: str
    # Handoff：Mentor 转交 Scout 的问题；handoff_count 用于防无限转交。
    handoff_query: str
    handoff_count: int
    # 专家证据：只写字段，不写 messages。
    doc_findings: list[dict[str, Any]]
    code_findings: list[dict[str, Any]]
    # 规划步骤。
    plan: list[dict[str, Any]]
    # Mentor 草稿与审核意见，均为图内中间产物。
    draft: str
    critique: str
    revision_count: int
    # 归一化引用，由 finalize 产出。
    citations: list[dict[str, Any]]
    # 当前执行的 agent，用于流式生命周期事件。
    current_agent: str
    # 每个专家本轮的执行状态：{"code_scout": {"status": "failed", "error": "...", "elapsed": 1.2}}
    # 只写自己的 key，并行时互不覆盖；由 supervisor 每轮重置为 {}。
    expert_status: dict[str, dict[str, Any]]
    # agent 执行轨迹，追加型，便于前端和调试。
    timeline: Annotated[list[dict[str, Any]], operator.add]