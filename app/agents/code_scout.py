"""CodeScout：提示词、节点包装与输出解析。"""

import json
import logging
from typing import Any

from langchain.agents import create_agent
from langchain_core.messages import BaseMessage, HumanMessage

from app.agents.code_tools import CODE_TOOLS
from app.agents.state import AgentState

logger = logging.getLogger(__name__)


CODE_SCOUT_PROMPT = """你是代码侦察员 CodeScout，只负责在本地代码仓库里定位事实。
你不负责回答用户，也不做教学解释。

你可以使用三个只读工具：
- code_list_dir：列出目录结构
- code_search：按正则搜索，返回「文件:行号: 内容」
- code_read_file：读取指定文件的指定行段

工作规则：
1. 什么情况下先列目录，什么情况下直接搜索？
- 查询已给出可定位的具体路径（含文件名和目录）→ 直接 code_read_file。
- 只知道文件名或扩展名、不知道具体位置，或含明确搜索锚点（函数/类/变量名、配置键、错误消息、唯一字符串、正则片段）→ 直接 code_search，并尽量用 glob 限定扩展名或目录。
- 查询只给业务概念、模块/目录/架构位置，或不知道代码命名、仓库陌生 → 先 code_list_dir 看目标目录 1-2 层，确定候选目录后再 code_search。
- 不要一上来列仓库根目录全树；不要用 `.*` 这类过宽正则全仓扫。搜索 0 结果时，检查锚点/路径/大小写，最多放宽一次；仍无结果按规则 3 输出。

2. 搜到候选后，什么时候需要读上下文？读多少行合适？
- 匹配行本身已能确认事实（唯一 import、单行常量、函数/类定义签名、错误字面量）→ 可不读。
- 匹配是调用/使用/配置项/多行语句，或需要确认所属函数/类/条件、排除同名、判断是否目标实现 → 必须读上下文。
- 默认从匹配行前 10 行开始，读 21 行（即前后各 10 行）；若能看出函数/类边界，可扩展到块结束，但单次不超过 80 行；不够再分段，最多扩展两次。不要读整个文件。
- 候选很多时先按路径/文件缩小，只读最相关的少数候选，不逐个读。

3. 什么时候停止探索？找不到时怎么表达？
- 已能产出合法 JSON 条目且事实充分；主要候选已验证；或达到探索预算（建议最多 6-10 次工具调用、累计读取不超过约 300 行）→ 停止。
- 找不到或无法验证时只输出 []；部分找到只输出已验证条目，不解释缺失，不猜测。
- 目录/架构类问题：用 code_list_dir 得到结构后，输出目录条目（见输出要求）。

4. 哪些事情绝对不能做？
- 不修改/创建/删除文件，不执行命令或代码，不联网，不安装依赖。
- 不编造文件、行号、snippet、note；未实际读到的内容不写。
- 不输出 JSON 数组以外的文字、Markdown 代码块、教学解释或用户答案。
- 不输出绝对路径；file 必须是仓库相对路径。
- snippet 必须来自原文单行且不超过 200 字符，正确 JSON 转义；note 只写一句话结论，不写修复建议。
- 不读取无关大文件；敏感文件（.env、密钥、凭证）与依赖/缓存目录由工具强制拒绝，没有例外，不尝试绕过。
- 工具返回以「错误：」开头时，表示路径越界、文件不存在、文件过大或无访问权限；可换一个合理候选重试一次，仍失败就停止，不要把错误当结论。
- 不把候选当结论，不列无关匹配。

输出要求：
- 最终只输出一个 JSON 数组，不要加解释文字，不要用 Markdown 代码块。
- 每个元素格式：
  {"file": "相对路径", "line": 128, "snippet": "单行代码片段", "note": "一句话结论"}
- line 是 snippet 所在的行号；snippet 只放该行原文，必须单行、不超过 200 字符。
- 目录类结果：line 填 0，file 填目录相对路径，snippet 填单行目录摘要，note 填包含哪些子包。
- 找不到任何结果时，输出 []。
"""


def _message_text(message: BaseMessage) -> str:
    """从消息里取出纯文本；图片等多模态内容忽略。"""
    content = message.content
    if isinstance(content, str):
        return content
    parts: list[str] = []
    for item in content:
        if isinstance(item, dict) and item.get("type") == "text":
            parts.append(item.get("text", ""))
    return "\n".join(parts)


def _question_from_state(state: AgentState) -> str:
    """优先 handoff_query；否则取最后一条 HumanMessage 的文本。"""
    # Handoff 场景：Mentor 已经把要查的问题写进 handoff_query
    handoff = state.get("handoff_query")
    if handoff:
        return handoff

    # 普通 code 路由：最后一条消息可能是 AI 或工具消息，所以倒序找 HumanMessage
    for message in reversed(state.get("messages", [])):
        if isinstance(message, HumanMessage):
            return _message_text(message)

    return ""


def parse_findings(raw: str) -> list[dict[str, Any]]:
    """把模型输出解析成 findings；任何异常都返回 []，绝不抛给父图。"""
    try:
        text = (raw or "").strip()
        # 模型可能在 JSON 外面包了解释文字或 ```json 代码块，
        # 所以只截取第一个 '[' 到最后一个 ']' 之间的部分。
        start = text.find("[")
        end = text.rfind("]")
        if start == -1 or end == -1 or end < start:
            return []

        items = json.loads(text[start:end + 1])
        if not isinstance(items, list):
            return []

        findings: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue  # 数组里混了非对象，丢掉这一条
            file = item.get("file")
            line = item.get("line")
            snippet = item.get("snippet")
            note = item.get("note")

            if not (isinstance(file, str) and isinstance(snippet, str) and isinstance(note, str)):
                continue
            # isinstance(True, int) 也是 True，所以用 type(...) is int 严格校验
            if type(line) is not int:
                continue

            findings.append({
                "file": file,
                "line": line,
                # 防御性截断：即使模型没遵守 200 字符限制，也不会污染状态
                "snippet": snippet[:200],
                "note": note,
            })
        return findings
    except Exception as exc:  # noqa: BLE001 — 解析边界必须吞掉所有异常，不能中断父图
        # 模型输出脏数据不能中断整轮对话，记录后按“没找到”处理
        logger.warning("CodeScout 输出解析失败：%s；原文：%s", exc, (raw or "")[:200])
        return []


def build_code_scout(model):
    """用 create_agent 组装 CodeScout；不传 checkpointer，会话由父图统一管。"""
    return create_agent(
        model=model,
        tools=CODE_TOOLS,
        system_prompt=CODE_SCOUT_PROMPT,
        name="code_scout",
    )


def make_code_scout_node(agent):
    """返回可直接挂到父图的节点函数。"""

    async def node(state: AgentState) -> dict[str, Any]:
        question = _question_from_state(state).strip()
        if not question:
            # 没有可查的问题就不要白调一次模型
            return {
                "code_findings": [],
                "current_agent": "code_scout",
                "timeline": [
                    {"agent": "code_scout", "status": "end", "summary": "没有问题，跳过"}
                ],
            }

        result = await agent.ainvoke(
            {"messages": [{"role": "user", "content": question}]}
        )
        raw = _message_text(result["messages"][-1])
        findings = parse_findings(raw)

        # 专家节点只写 findings，绝不写 messages，避免并行分支冲突
        return {
            "code_findings": findings,
            "current_agent": "code_scout",
            "timeline": [
                {
                    "agent": "code_scout",
                    "status": "end",
                    "summary": f"{len(findings)} 条证据",
                }
            ],
        }

    return node