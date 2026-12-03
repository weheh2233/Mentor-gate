"""Handoff 能力最小验证脚本（直接运行，不是 pytest 用例）。

目的：在写任何业务代码前，实测以下机制在当前 langgraph 1.2.14 下的真实行为：

1. create_agent 子图里的工具返回 Command(goto="code_scout", graph=Command.PARENT)
   能否跳到父图节点；
2. 该 Command 的 update 是否写进父图状态（handoff_query / handoff_count）；
3. code_scout 完成后回到 mentor 的边，由父图固定边定义是否可行；
4. 工具里 ToolRuntime.state 能否读到父图传入的 handoff_count，从而防无限循环；
5. HITL 审批与 Handoff 同时存在时，resume 之后 Command 跳转是否仍然生效。

运行：.venv/Scripts/python.exe unit_tests/spike_handoff.py
"""

from __future__ import annotations

import asyncio
from typing import Annotated, NotRequired, TypedDict

from langchain.agents import AgentState, create_agent
from langchain.agents.middleware import HumanInTheLoopMiddleware
from langchain.tools import ToolRuntime
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import Command


# ---------------------------------------------------------------------------
# 状态：父子图都声明同名键，Command.PARENT 的 update 才有落点。
# ---------------------------------------------------------------------------
class ParentState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    handoff_query: NotRequired[str]
    handoff_count: NotRequired[int]
    code_findings: NotRequired[str]


class MentorState(AgentState):
    # 显式声明，子图内 ToolRuntime.state 才可能读到父图传下来的计数。
    handoff_query: NotRequired[str]
    handoff_count: NotRequired[int]


# ---------------------------------------------------------------------------
# 脚本化模型：按顺序吐出预置消息，强制产生指定工具调用，不连真实 API。
# ---------------------------------------------------------------------------
class ScriptedChatModel(BaseChatModel):
    responses: list[AIMessage]
    cursor: int = 0

    @property
    def _llm_type(self) -> str:
        return "scripted-fake"

    def bind_tools(self, tools, **kwargs):  # create_agent 构建时会调用
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        idx = min(self.cursor, len(self.responses) - 1)
        self.cursor += 1
        # 清空 id，交给 add_messages 重新分配，避免重复 id 被去重。
        msg = self.responses[idx].model_copy(update={"id": None})
        return ChatResult(generations=[ChatGeneration(message=msg)])


def _handoff_call(tool_call_id: str, question: str) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[
            {
                "name": "handoff_to_code_scout",
                "args": {"question": question},
                "id": tool_call_id,
            }
        ],
    )


# ---------------------------------------------------------------------------
# Handoff 工具：读 handoff_count，第一次返回 Command.PARENT，第二次拒绝。
# ---------------------------------------------------------------------------
@tool
def handoff_to_code_scout(question: str, runtime: ToolRuntime) -> Command | str:
    """把纯代码定位类问题转交给代码侦察员 CodeScout。question 要写明想定位什么。"""
    count = runtime.state.get("handoff_count", 0)
    print(f"  [tool] runtime.state handoff_count = {count}")
    if count >= 1:
        # 不返回 Command，ToolNode 会把它当普通字符串结果，控制权不会再次跳走。
        return "本轮已经转交过一次，请基于已有信息直接作答，不要再次转交。"
    # 子图通过 Command.PARENT 跳出时，子图在跳转前的状态更新不会回写父图，
    # 触发跳转的 AIMessage(tool_calls) 会丢失，留下孤儿 ToolMessage。
    # 这里把它一起塞进 update，保证父图消息序列完整。
    trigger = runtime.state["messages"][-1]
    print(f"  [tool] 补回触发消息: {type(trigger).__name__} id={getattr(trigger, 'id', None)}")
    return Command(
        goto="code_scout",
        graph=Command.PARENT,
        update={
            "handoff_query": question,
            "handoff_count": count + 1,
            "messages": [
                trigger,
                ToolMessage(content="已转交代码侦察", tool_call_id=runtime.tool_call_id),
            ],
        },
    )


# ---------------------------------------------------------------------------
# Scout 节点：只写 findings，不写 messages。
# ---------------------------------------------------------------------------
scout_calls: list[str | None] = []


def code_scout(state: ParentState) -> dict:
    query = state.get("handoff_query")
    scout_calls.append(query)
    print(f"  [scout] 收到 handoff_query = {query!r}")
    return {"code_findings": f"[scout] 已定位“{query}”的相关实现"}


def build_graph(model, *, hitl: bool = False):
    middleware = []
    if hitl:
        middleware.append(
            HumanInTheLoopMiddleware(
                interrupt_on={
                    "handoff_to_code_scout": {"allowed_decisions": ["approve", "reject"]}
                }
            )
        )
    mentor = create_agent(
        model=model,
        tools=[handoff_to_code_scout],
        state_schema=MentorState,
        middleware=middleware,
        name="mentor",
    )
    graph = StateGraph(ParentState)
    graph.add_node("mentor", mentor)
    graph.add_node("code_scout", code_scout)
    graph.add_edge(START, "mentor")
    graph.add_edge("code_scout", "mentor")  # 回边由父图固定定义
    graph.add_edge("mentor", END)
    return graph.compile(checkpointer=MemorySaver())


def _dump(tag: str, result: dict) -> None:
    print(f"\n[{tag}] 顶层 keys: {list(result.keys())}")
    for m in result.get("messages", []):
        kind = type(m).__name__
        calls = getattr(m, "tool_calls", None)
        content = (m.content or "")[:40].replace("\n", " ")
        print(f"  - {kind}: content={content!r} tool_calls={calls}")
    print(f"  handoff_query = {result.get('handoff_query')!r}")
    print(f"  handoff_count = {result.get('handoff_count')!r}")
    print(f"  code_findings = {result.get('code_findings')!r}")


# ---------------------------------------------------------------------------
# 场景 A：纯 Handoff —— 跳转、状态回写、回边、防循环。
# ---------------------------------------------------------------------------
async def scenario_a() -> None:
    print("\n==== 场景 A：跳转 + 父图状态 + 回边 + 防循环 ====")
    scout_calls.clear()
    model = ScriptedChatModel(
        responses=[
            _handoff_call("call_a1", "chat_stream 在哪定义"),
            _handoff_call("call_a2", "再查一次（应被防循环拦下）"),
            AIMessage(content="最终答复：基于代码侦察结果给出答案。"),
        ]
    )
    result = await build_graph(model).ainvoke(
        {"messages": [{"role": "user", "content": "chat_stream 在哪定义？"}]},
        {"configurable": {"thread_id": "a"}},
    )
    _dump("A", result)
    print(f"  scout 实际执行次数 = {len(scout_calls)}（期望 1）")


# ---------------------------------------------------------------------------
# 场景 B：HITL 审批 + Handoff —— resume 后跳转是否仍生效。
# ---------------------------------------------------------------------------
async def scenario_b() -> None:
    print("\n==== 场景 B：HITL 先审批，resume 后跳转 ====")
    scout_calls.clear()
    model = ScriptedChatModel(
        responses=[
            _handoff_call("call_b1", "config.py 里 Settings 在哪"),
            AIMessage(content="HITL 放行后的最终答复。"),
        ]
    )
    graph = build_graph(model, hitl=True)
    config = {"configurable": {"thread_id": "b"}}

    first = await graph.ainvoke(
        {"messages": [{"role": "user", "content": "Settings 在哪定义？"}]}, config
    )
    print(f"  第一次 invoke 顶层 keys: {list(first.keys())}")
    pending = first.get("__interrupt__")
    print(f"  是否触发中断: {bool(pending)}")
    if pending:
        print(f"  interrupt payload: {pending}")

    resumed = await graph.ainvoke(
        Command(resume={"decisions": [{"type": "approve"}]}), config
    )
    _dump("B", resumed)
    print(f"  scout 实际执行次数 = {len(scout_calls)}（期望 1）")


async def main() -> None:
    await scenario_a()
    await scenario_b()


if __name__ == "__main__":
    asyncio.run(main())