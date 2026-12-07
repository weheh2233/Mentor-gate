"""Phase 2 审查图：scope → diff_analyst → deterministic_checks → report_writer。

图只负责编排，节点自己决定读写哪些 state 键。
checkpointer 可选：CLI/测试可以不传；worker 传 AsyncPostgresSaver 以支持续跑。
"""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from app.review.agents.analyst import make_diff_analyst
from app.review.workflow.checks import checks_node
from app.review.workflow.context import ReviewContext
from app.review.agents.doc_researcher import make_doc_researcher
from app.review.workflow.report import report_writer
from app.review.workflow.scope import decide_checks
from app.review.workflow.state import ReviewState


def scope_node(state: ReviewState) -> dict:


    """确定性规则：读 change_facts，决定要跑哪些检查项。"""
    checks = list(decide_checks(state.get("change_facts") or {}))
    return {
        "checks_to_run": checks,
        "timeline": [{"node": "scope", "checks": checks}],
    }


def build_review_graph(
    model, *, agent_factory=None, doc_researcher_node=None, checkpointer=None,
) -> CompiledStateGraph:
    """构建并编译图。

    scope 同时分叉给 diff_analyst 和 doc_researcher，两者都写完后
    才进入 deterministic_checks。agent_factory / doc_researcher_node
    仅供测试注入假实现；checkpointer 传给 compile，用于断点续跑。
    """
    graph = StateGraph(ReviewState, context_schema=ReviewContext)
    graph.add_node("scope", scope_node)
    analyst_node = (
        make_diff_analyst(model)
        if agent_factory is None
        else make_diff_analyst(model, agent_factory)
    )
    graph.add_node("diff_analyst", analyst_node)
    graph.add_node(
        "doc_researcher",
        doc_researcher_node or make_doc_researcher(model),
    )
    graph.add_node("deterministic_checks", checks_node)
    graph.add_node("report_writer", report_writer)

    graph.add_edge(START, "scope")
    # 并行分叉
    graph.add_edge("scope", "diff_analyst")
    graph.add_edge("scope", "doc_researcher")
    # 汇合：两条边都到达后才执行检查
    graph.add_edge("diff_analyst", "deterministic_checks")
    graph.add_edge("doc_researcher", "deterministic_checks")
    graph.add_edge("deterministic_checks", "report_writer")
    graph.add_edge("report_writer", END)
    return graph.compile(checkpointer=checkpointer)