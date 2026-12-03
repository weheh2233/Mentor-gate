"""纯函数路由规则。

不依赖模型、数据库、网络：只根据用户这一条消息的文本产出路由标签。
Phase 1 在外层读取 needs_model，决定是否再调用一次小模型复核。

判断优先级（与计划 4.1 一致）：
1. 计划类强信号 → plan；
2. 同时命中代码与文档信号 → both；
3. 只命中代码 → code；
4. 只命中文档 → doc；
5. 都没命中 → chat；若消息含糊，打 needs_model 标记。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.agents.state import Route

# ---------------------------------------------------------------------------
# 中文关键词：子串匹配即可，中文没有词边界。
# ---------------------------------------------------------------------------
PLAN_KEYWORDS = (
    "帮我上手", "上手这个项目", "学习路径", "学习路线", "先学什么", "从哪开始",
    "从哪学", "入门路线", "入门路径", "熟悉项目", "学习计划", "怎么学这个项目",
)

CODE_KEYWORDS = (
    "代码", "源码", "函数", "接口", "调用链", "目录结构", "代码库", "源文件",
    "在哪定义", "在哪实现", "在哪调用", "定义在哪", "实现在哪", "实现位置",
    "类定义", "抽象类",
)

DOC_KEYWORDS = (
    "文档", "手册", "规范", "流程", "制度", "讲义", "课件", "教材", "说明书",
    "知识库", "培训材料", "培训资料", "规章制度",
)

VAGUE_KEYWORDS = ("这个", "那个", "它", "怎么弄", "怎么办", "咋弄", "搞一下", "看看")

# ---------------------------------------------------------------------------
# 拉丁文信号：文件扩展名、路径、@提及、英文关键词。
# 扩展名后用负向断言而非 \b：中文字符也算 \w，"app.py里" 用 \b 会漏匹配。
# ---------------------------------------------------------------------------
_FILE_EXT = re.compile(
    r"\.(?:py|java|ts|tsx|js|jsx|go|rs|kt|kts|cpp|cc|c|h|hpp|cs|php|rb|swift|scala|lua|sql|sh|yaml|yml|toml|xml)"
    r"(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
_PATH_LIKE = re.compile(r"[\w.\-]+[\\/][\w.\-\\/]+")
_AT_MENTION = re.compile(r"@[A-Za-z_][\w.]*")
_EN_CODE = re.compile(
    r"\b(?:function|method|class|interface|source\s+code|codebase|repository|implementation|defined)\b",
    re.IGNORECASE,
)
_EN_DOC = re.compile(
    r"\b(?:document|documents|docs|manual|specification|spec|policy|handbook|courseware)\b",
    re.IGNORECASE,
)
_EN_PLAN = re.compile(
    r"\b(?:learning\s+path|roadmap|getting\s+started|where\s+to\s+start)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class RouteDecision:
    route: Route
    reason: str
    needs_model: bool = False


def _keyword_hits(text: str, keywords: tuple[str, ...]) -> list[str]:
    return [kw for kw in keywords if kw in text]


def _regex_hits(text: str, patterns: tuple[re.Pattern[str], ...]) -> list[str]:
    hits: list[str] = []
    for pattern in patterns:
        match = pattern.search(text)
        if match:
            hits.append(match.group(0))
    return hits


def _code_signals(text: str) -> list[str]:
    return (
        _keyword_hits(text, CODE_KEYWORDS)
        + _regex_hits(text, (_FILE_EXT, _PATH_LIKE, _AT_MENTION, _EN_CODE))
    )


def _doc_signals(text: str) -> list[str]:
    return _keyword_hits(text, DOC_KEYWORDS) + _regex_hits(text, (_EN_DOC,))


def _plan_signals(text: str) -> list[str]:
    return _keyword_hits(text, PLAN_KEYWORDS) + _regex_hits(text, (_EN_PLAN,))


def route_message(text: str) -> RouteDecision:
    """根据一条用户消息给出路由决策。空消息或纯标点按闲聊处理。"""
    text = (text or "").strip()
    if not text:
        return RouteDecision(route="chat", reason="空消息，按闲聊处理")

    plan_hits = _plan_signals(text)
    if plan_hits:
        return RouteDecision(route="plan", reason=f"命中计划信号：{'、'.join(plan_hits)}")

    code_hits = _code_signals(text)
    doc_hits = _doc_signals(text)
    if code_hits and doc_hits:
        return RouteDecision(
            route="both",
            reason=f"同时命中代码（{'、'.join(code_hits)}）与文档（{'、'.join(doc_hits)}）信号",
        )
    if code_hits:
        return RouteDecision(route="code", reason=f"命中代码信号：{'、'.join(code_hits)}")
    if doc_hits:
        return RouteDecision(route="doc", reason=f"命中文档信号：{'、'.join(doc_hits)}")

    vague_hits = _keyword_hits(text, VAGUE_KEYWORDS)
    if vague_hits:
        return RouteDecision(
            route="chat",
            reason=f"规则无法判断（含糊词：{'、'.join(vague_hits)}），建议模型复核",
            needs_model=True,
        )
    return RouteDecision(route="chat", reason="未命中规则，按闲聊处理")