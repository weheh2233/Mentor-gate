"""模型输出的通用解析工具，供 diff_analyst / doc_researcher 共用。"""

from __future__ import annotations

import json
from typing import Any

from langchain_core.messages import AIMessage


def message_text(message: AIMessage) -> str:
    """部分 provider 的 content 是 block 列表，统一取文本。"""
    content = message.content
    if isinstance(content, str):
        return content
    return "".join(
        block.get("text", "") for block in content if isinstance(block, dict)
    )


def last_ai_text(messages: list) -> str:
    """从后往前找最后一条有文本的 AIMessage。

    agent 的最后一条消息不一定是最终答案（可能停在工具调用）。
    """
    for message in reversed(messages):
        if isinstance(message, AIMessage) and message.content:
            return message_text(message)
    return ""


def extract_json_object(text: str) -> dict[str, Any]:
    """截出最外层 JSON 对象，容忍代码块和前后寒暄。"""
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("模型输出里没有 JSON 对象")
    data = json.loads(text[start:end + 1])
    if not isinstance(data, dict):
        raise ValueError("模型输出的 JSON 不是对象")
    return data