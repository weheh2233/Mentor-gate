"""聊天领域：运行配置、消息打包、耗时回写、重新生成、中断载荷。"""

from datetime import datetime, timezone

from fastapi import HTTPException
from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage, ToolMessage

from app.models import User
from app.services.conversation_service import content_text, extract_images, thread_key


def build_chat_config(
    user: User,
    thread_id: str,
    *,
    run_name: str | None = None,
    tags: list[str] | None = None,
) -> dict:
    internal_thread_id = thread_key(user, thread_id)
    config = {
        "configurable": {"thread_id": internal_thread_id},
        # LangSmith 用这个字段把同一会话的多轮 trace 聚合到一个 Thread 中。
        # 只发送数据库用户 ID 和内部会话 ID，不发送用户名、JWT 或 API Key。
        "metadata": {
            "thread_id": internal_thread_id,
            "user_id": str(user.id),
        },
    }
    if run_name:
        config["run_name"] = run_name
    if tags:
        config["tags"] = tags
    return config


def interrupt_payload(result: dict) -> dict | None:
    """从 invoke 结果中提取待审批请求；命中中断返回响应体，否则返回 None。"""
    interrupts = result.get("__interrupt__")
    if not interrupts:
        return None
    value = interrupts[0].value
    return {
        "status": "awaiting_approval",
        "action_requests": value["action_requests"],
        "review_configs": value["review_configs"],
    }


def count_images_in_state(state) -> int:
    """统计当前 checkpoint 中用户消息的图片总数。"""
    count = 0
    for msg in state.values.get("messages", []):
        if isinstance(msg, HumanMessage):
            count += len(extract_images(msg.content))
    return count


def timed_user_message(content: str, images: list[str] | None = None) -> HumanMessage:
    """构建带时间戳的用户消息，支持文本 + 图片。"""
    if not images:
        message_content = content
    else:
        # 构建内容块数组：文本在前，图片在后
        message_content = [{"type": "text", "text": content}]
        for img_url in images:
            message_content.append({
                "type": "image_url",
                "image_url": {"url": img_url}
            })

    return HumanMessage(
        content=message_content,
        additional_kwargs={"timestamp": datetime.now(timezone.utc).isoformat()},
    )


async def store_assistant_timing(agent, config: dict, elapsed: float) -> None:
    """把本轮耗时和时间戳写回最后一条助手消息的 checkpoint。"""
    snapshot = await agent.aget_state(config)
    for message in reversed(snapshot.values.get("messages", [])):
        if not isinstance(message, AIMessage) or not content_text(message.content):
            continue
        metadata = {
            **message.additional_kwargs,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "elapsed": elapsed,
        }
        await agent.aupdate_state(
            config,
            {"messages": [message.model_copy(update={"additional_kwargs": metadata})]},
        )
        return


async def prepare_regeneration(agent, config: dict) -> str:
    """从 checkpoint 中删除最近一轮用户消息及其回复，并返回原文用于重新生成。"""
    snapshot = await agent.aget_state(config)
    messages = list(snapshot.values.get("messages", []))
    user_index = next(
        (
            index
            for index in range(len(messages) - 1, -1, -1)
            if isinstance(messages[index], HumanMessage)
            and messages[index].additional_kwargs.get("lc_source") != "summarization"
        ),
        None,
    )
    if user_index is None:
        raise HTTPException(status_code=409, detail="没有可重新生成的用户消息")

    turn_messages = messages[user_index:]
    if not any(isinstance(message, AIMessage) for message in turn_messages[1:]):
        raise HTTPException(status_code=409, detail="最近一轮还没有完成回复")
    if any(
        (isinstance(message, ToolMessage) and message.name == "save_user_memory")
        or (
            isinstance(message, AIMessage)
            and any(call.get("name") == "save_user_memory" for call in message.tool_calls)
        )
        for message in turn_messages
    ):
        raise HTTPException(
            status_code=409,
            detail="最近一轮已执行长期记忆写入，暂不支持重新生成以避免重复副作用",
        )
    if any(not message.id for message in turn_messages):
        raise HTTPException(status_code=409, detail="最近一轮消息缺少 checkpoint 标识")

    original_text = content_text(messages[user_index].content)
    await agent.aupdate_state(
        config,
        {"messages": [RemoveMessage(id=message.id) for message in turn_messages]},
    )
    return original_text