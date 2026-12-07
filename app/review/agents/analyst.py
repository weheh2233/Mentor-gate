"""diff_analyst 节点：agent 在变更事实之上按需读 diff，再写摘要。

边界（计划 §6.2）：
- 可调用只读工具核实细节；行号只能来自工具返回值或变更事实；
- 模型不可用或输出不合法时降级为规则摘要，节点不抛异常、不阻断报告；
- 节点只返回增量：change_summary + timeline。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from langchain.agents import create_agent
from langchain.agents.middleware import ToolCallLimitMiddleware
from langchain.chat_models import init_chat_model
from langchain_core.messages import HumanMessage, SystemMessage

from app.config import settings
from app.review.agents.parsing import extract_json_object, last_ai_text
from app.review.diff.render import render_change_facts
from app.review.workflow.state import ReviewState
from app.review.agents.tools import make_review_tools

MAX_TOOL_CALLS = 8

SYSTEM_PROMPT = """你是发布风险审查流程中的“变更分析师”。
你可以调用只读工具核实细节：
- git_diff(paths)：查看本次变更中一个或多个文件的完整 diff（带新旧行号）；
- read_repo_file(path, start_line, max_lines)：读取文件上下文。

硬性规则：
1. 不得编造文件路径、行号、配置键、依赖名；highlights 里的 file 必须出现在【文件】列表中。
2. 行号只能来自工具返回或变更事实；不确定时 line 填 null。
3. 最多调用工具 8 次；核实完可疑点后直接输出结果。
4. 只输出一个 JSON 对象，不要 Markdown 代码块，不要额外解释。
输出结构：
{"summary": "2~4 句变更摘要",
 "highlights": [{"file": "路径", "line": 行号或 null, "note": "值得人看的一点"}]}"""

# DeepSeek 通过 OpenAI 兼容协议接入；声明工具调用与结构化输出能力
custom_profile = {
    "max_input_tokens": 100_000,
    "tool_calling": True,
    "structured_output": True,
}


def default_model():
    """与聊天共用 DeepSeek 配置；temperature=0.2 让审查结果更稳定但不至于完全重复。"""
    return init_chat_model(
        model=settings.deepseek_model,
        model_provider="openai",
        profile=custom_profile,
        base_url=settings.deepseek_base_url,
        api_key=settings.deepseek_api_key,
        temperature=0.2,
    )


def _clean_highlights(raw: Any, facts: dict[str, Any]) -> list[dict[str, Any]]:
    """只保留能追溯到变更事实的条目，防止模型编造文件。"""
    allowed_files = {f["path"] for f in facts.get("files", [])}
    out: list[dict[str, Any]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        file = item.get("file")
        note = item.get("note")
        if file not in allowed_files or not isinstance(note, str) or not note.strip():
            continue
        line = item.get("line")
        out.append({
            "file": file,
            "line": line if isinstance(line, int) and line > 0 else None,
            "note": note.strip(),
        })
    return out


def _fallback_summary(facts: dict[str, Any], reason: str) -> dict[str, Any]:
    """模型不可用时的规则摘要：保证报告仍能生成。"""
    totals = facts.get("totals") or {}
    areas = []
    if facts.get("symbols"):
        areas.append("符号")
    if facts.get("config_keys"):
        areas.append("配置键")
    if facts.get("migrations"):
        areas.append("数据库迁移")
    if facts.get("dependencies"):
        areas.append("依赖")
    if facts.get("tests_touched"):
        areas.append("测试")

    summary = (
        f"本次变更涉及 {totals.get('files', 0)} 个文件，"
        f"+{totals.get('additions', 0)}/-{totals.get('deletions', 0)}。"
    )
    if areas:
        summary += "检测到" + "、".join(areas) + "相关变化。"
    return {
        "summary": summary,
        "highlights": [],
        "status": "failed",
        "error": reason,
    }


def make_diff_analyst(
    model: Any,
    agent_factory: Callable[..., Any] = create_agent,
) -> Callable[[ReviewState], dict[str, Any]]:
    """把模型和 agent 工厂绑定进节点。

    agent_factory 默认 create_agent；测试可注入假工厂，
    这样不用真的构造 chat model 或访问网络。
    """

    def diff_analyst(state: ReviewState) -> dict[str, Any]:
        facts = state.get("change_facts") or {}
        tool_trace: list[dict[str, Any]] = []
        try:
            if model is None:
                result = _fallback_summary(facts, "已按 --no-llm 跳过模型")
            else:
                repo_path = state.get("repo_path")
                if not repo_path:
                    raise ValueError("状态里缺少 repo_path")

                tools = make_review_tools(
                    Path(repo_path), facts["base"], facts["head"],
                )
                agent = agent_factory(
                    model=model,
                    tools=tools,
                    system_prompt=SYSTEM_PROMPT,
                    middleware=[ToolCallLimitMiddleware(run_limit=MAX_TOOL_CALLS)],
                )
                user_prompt = (
                    "以下是本次变更的事实：\n\n"
                    f"{render_change_facts(facts)}\n\n"
                    "可疑点可以用工具核实，然后按约定 JSON 输出。"
                )
                response = agent.invoke({
                    "messages": [{"role": "user", "content": user_prompt}],
                })
                messages = response.get("messages") or []
                # 记录 agent 实际调用了哪些工具，供报告和调试回溯
                tool_trace = [
                    {"name": call.get("name"), "args": call.get("args", {})}
                    for m in messages
                    for call in (getattr(m, "tool_calls", []) or [])
                ][:MAX_TOOL_CALLS]

                data = extract_json_object(last_ai_text(messages))
                summary = str(data.get("summary") or "").strip()
                if not summary:
                    raise ValueError("模型未返回 summary")
                result = {
                    "summary": summary,
                    "highlights": _clean_highlights(data.get("highlights"), facts),
                    "status": "ok",
                }
        except Exception as exc:  # 单节点失败不能阻断整份报告（计划 §7.2）
            result = _fallback_summary(facts, f"{type(exc).__name__}: {exc}"[:300])

        return {
            "change_summary": result,
            "timeline": [{
                "node": "diff_analyst",
                "status": result["status"],
                "tool_calls": len(tool_trace),
                "tool_trace": tool_trace,
            }],
        }

    return diff_analyst