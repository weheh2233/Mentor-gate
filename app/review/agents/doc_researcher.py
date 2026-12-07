"""doc_researcher：带工具循环的检索 Agent。

循环：改写 query → search_docs → 看证据 → 判断是否足够 → 不够再改写。
停止条件：
1. 每个实体都有证据，或模型把实体放进 missing；
2. 工具调用达到 MAX_SEARCH_CALLS；
3. 模型输出最终 JSON。

工具、证据账本、解析和降级函数在 app/review/docs.py。
"""

from __future__ import annotations

from typing import Any, Callable

from langchain.agents import create_agent
from langchain.agents.middleware import ToolCallLimitMiddleware
from langgraph.runtime import Runtime

from app.database import SessionLocal
from app.rag.retrieval import search_knowledge
from app.review.workflow.context import ReviewContext
from app.review.agents.doc_search import (
    EvidenceStore,
    build_entities,
    fallback_findings,
    make_search_docs_tool,
    resolve_findings,
)
from app.review.agents.parsing import extract_json_object, last_ai_text
from app.review.diff.render import render_change_facts
from app.review.workflow.state import ReviewState

MAX_SEARCH_CALLS = 6

DOC_SYSTEM_PROMPT = """你是发布风险审查流程中的“文档研究员”。
目标：为下面每个变更实体，在知识库中找到可引用的规范/部署/架构文档。

工作方式（必须循环）：
1. 为实体选择检索词，调用 search_docs(query, entity)；
2. 阅读返回的标题、heading、snippet，判断是否真的支撑该实体；
3. 如果不够，改写 query 再查；同一个实体最多尝试 3 次；
4. 总检索次数不超过 6 次；
5. 确实找不到就放进 missing，不要编造。

硬性规则：
- 只能引用工具返回的 evidence_id，不得自己写页码、标题或文档名；
- 只输出一个 JSON 对象，不要 Markdown 代码块，不要额外解释。

输出结构：
{"findings": [{"entity": "config:timeout", "evidence_ids": ["e1"], "reason": "文档规定了默认值"}],
 "missing": ["api:app/routers/chat.py"]}"""


def _timeline(
    *, status: str, mode: str, store: EvidenceStore,
    findings: int, missing: int, error: str | None = None,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "node": "doc_researcher",
        "status": status,
        "mode": mode,
        "queries": list(store.queries),  # 保留改写轨迹，便于审计
        "findings": findings,
        "missing": missing,
    }
    if error:
        entry["error"] = error
    return entry


def make_doc_researcher(
    model: Any,
    *,
    agent_factory: Callable[..., Any] = create_agent,
    searcher: Callable[..., list[dict]] = search_knowledge,
    session_factory: Callable[[], Any] = SessionLocal,
) -> Callable[..., dict[str, Any]]:
    """构建 agent 节点；searcher / session / agent 工厂都可注入用于测试。"""

    def doc_researcher(
        state: ReviewState, runtime: Runtime[ReviewContext],
    ) -> dict[str, Any]:
        facts = state.get("change_facts") or {}
        entities = build_entities(facts)
        user_id = runtime.context.user_id

        if not entities:
            return {
                "doc_findings": [],
                "doc_missing": [],
                "doc_status": "empty",
                "timeline": [_timeline(
                    status="empty", mode="skip", store=EvidenceStore(),
                    findings=0, missing=0,
                )],
            }

        store = EvidenceStore()
        mode = "fallback" if model is None else "agent"
        cards: list[dict] = []
        missing: list[str] = []
        error: str | None = None
        status = "failed"

        try:
            if model is None:
                cards, missing, store = fallback_findings(
                    entities,
                    searcher=searcher,
                    session_factory=session_factory,
                    user_id=user_id,
                )
            else:
                tool = make_search_docs_tool(
                    searcher=searcher,
                    session_factory=session_factory,
                    user_id=user_id,
                    store=store,
                )
                agent = agent_factory(
                    model=model,
                    tools=[tool],
                    system_prompt=DOC_SYSTEM_PROMPT,
                    middleware=[ToolCallLimitMiddleware(run_limit=MAX_SEARCH_CALLS)],
                )
                entity_lines = "\n".join(
                    f"- {e['entity']}：建议检索词：{e['query']}"
                    for e in entities
                )
                user_prompt = (
                    "以下是本次变更的事实：\n\n"
                    f"{render_change_facts(facts)}\n\n"
                    "【待查实体】\n"
                    f"{entity_lines}\n\n"
                    "请对每个实体循环检索：结果不够就改写 query 再查，"
                    "最后按约定 JSON 输出 findings 和 missing。"
                )
                response = agent.invoke({
                    "messages": [{"role": "user", "content": user_prompt}],
                })
                raw = extract_json_object(last_ai_text(response["messages"]))
                cards, missing = resolve_findings(
                    raw, store, {e["entity"] for e in entities},
                )
            status = "ok" if cards else "empty"
        except Exception as exc:  # 单节点失败不阻断报告
            error = f"{type(exc).__name__}: {exc}"[:200]
            cards, missing, status = [], [], "failed"

        return {
            "doc_findings": cards,
            "doc_missing": missing,
            "doc_status": status,
            "timeline": [_timeline(
                status=status, mode=mode, store=store,
                findings=len(cards), missing=len(missing), error=error,
            )],
        }

    return doc_researcher