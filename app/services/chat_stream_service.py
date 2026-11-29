"""流式聊天：生产者协程、SSE 编码与发送循环。"""

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable

from fastapi import HTTPException
from langchain_core.messages import ToolMessage
from sqlalchemy.orm import Session

from app.agents.bot import MAIN_MODEL_NODE
from app.config import settings
from app.llm.model_settings import agent_for_connection, mark_used, model_error_message
from app.models import User
from app.runtime.chat_streams import (
    CANCELLED_EVENT,
    STREAM_REPLAY_INTERVAL,
    ChatRun,
    ChatStreamRegistry,
)
from app.schemas.chat import ChatRequest
from app.services.chat_service import (
    count_images_in_state,
    prepare_regeneration,
    store_assistant_timing,
    timed_user_message,
)
from app.services.persona_service import bind_persona_after_chat

logger = logging.getLogger(__name__)


async def produce(
    agent,
    *,
    run: ChatRun,
    config: dict,
    context,
    req: ChatRequest,
    current: User,
    connection,
    db: Session,
) -> None:
    """跑一轮模型，把文本片段和状态事件放进 run.queue。"""
    started_at = time.perf_counter()
    try:
        # 检查配额（重新生成时不检查，因为不带新图）
        if not req.regenerate and req.images:
            snapshot = await agent.aget_state(config)
            current_count = count_images_in_state(snapshot)
            if current_count + len(req.images) > settings.max_images_per_thread:
                raise HTTPException(
                    422,
                    f"本会话最多 {settings.max_images_per_thread} 张图片，"
                    f"当前已有 {current_count} 张",
                )

        message = req.message
        if req.regenerate:
            message = await prepare_regeneration(agent, config)
        payload = {
            "messages": [
                timed_user_message(message, req.images if not req.regenerate else None)
            ]
        }
        # 生产协程只负责跑模型并把片段放入有界队列；暂停/发送由 SSE 协程处理。
        async for chunk, meta in agent.astream(
            payload, config, context=context, stream_mode="messages"
        ):
            # 只转发主模型节点的文本；中间件内部模型输出和工具原始结果不进入对话。
            if isinstance(meta, dict) and meta.get("langgraph_node") != MAIN_MODEL_NODE:
                continue
            if isinstance(chunk, ToolMessage) or not chunk.content:
                continue
            await run.queue.put({"delta": chunk.content})

        await asyncio.to_thread(mark_used, current.id, connection)
        state = await agent.aget_state(config)
        await asyncio.to_thread(
            # 同步函数放到工作线程里运行，避免数据库 I/O 卡住异步事件循环。
            bind_persona_after_chat,
            db,
            current,
            req.thread_id,
            state,
            req.persona_id,
        )
        interrupted = False
        # 检查是否有等待用户审批的操作
        for task in state.tasks:
            if task.interrupts:
                value = task.interrupts[0].value
                pending = {
                    "status": "awaiting_approval",
                    "action_requests": value["action_requests"],
                    "review_configs": value["review_configs"],
                }
                await run.queue.put(pending)
                interrupted = True
                break

        elapsed = round(time.perf_counter() - started_at, 2)
        if not interrupted:
            await store_assistant_timing(agent, config, elapsed)
        await run.queue.put({"type": "done", "elapsed": elapsed})
        await run.queue.put(None)
    except asyncio.CancelledError:
        raise
    except HTTPException as exc:
        await run.queue.put({"type": "error", "detail": exc.detail})
        await run.queue.put(None)
    except Exception as exc:
        logger.exception("聊天生成失败：%s", exc)
        await run.queue.put({"type": "error", "detail": model_error_message(exc)})
        await run.queue.put(None)


async def run_producer(app, connection, run: ChatRun, produce_kwargs: dict) -> None:
    """管理个人模型客户端的生命周期；取消时也会关闭 HTTP 连接。"""
    try:
        async with agent_for_connection(app, connection) as agent:
            await produce(agent, **produce_kwargs)
    except Exception as exc:
        await run.queue.put({"type": "error", "detail": model_error_message(exc)})
        await run.queue.put(None)


def encode_event(payload, sequence: int) -> str:
    """把数据包装成 SSE（服务器发送事件）格式。"""
    # payload 是 "[DONE]" 时原样放进 data:，不当普通 JSON 编码。
    data = "[DONE]" if payload == "[DONE]" else json.dumps(payload, ensure_ascii=False)
    # SSE id 便于前端识别发送顺序；服务端目前不保存历史事件供断线重放。
    return f"id: {sequence}\ndata: {data}\n\n"


async def stream_events(
    run: ChatRun,
    registry: ChatStreamRegistry,
    turn_id: str,
    start_producer: Callable[[], Awaitable[None]],
) -> AsyncIterator[str]:
    """SSE 发送循环：从队列取片段，处理暂停/恢复/取消。"""
    lock = None
    try:
        lock = await registry.activate(run)
        if not run.cancelled:
            run.producer = asyncio.create_task(start_producer())
        sequence = 0
        replay_remaining = 0  # 暂停后恢复时已积压的片段数
        sequence += 1
        run.last_sent_seq = sequence
        yield encode_event({"type": "started", "turn_id": turn_id}, sequence)
        while True:
            try:
                item = await asyncio.wait_for(run.queue.get(), timeout=15)
            except TimeoutError:
                yield ": keepalive\n\n"
                continue

            if item is CANCELLED_EVENT or run.cancelled:
                sequence += 1
                run.last_sent_seq = sequence
                yield encode_event(CANCELLED_EVENT, sequence)
                break
            was_paused = not run.resumed.is_set()
            # 暂停时保留当前片段和队列内容；继续后从这个片段接着发，不重跑模型。
            while not run.resumed.is_set() and not run.cancelled:
                try:
                    await asyncio.wait_for(run.resumed.wait(), timeout=15)
                except TimeoutError:
                    yield ": keepalive\n\n"
            if run.cancelled:
                sequence += 1
                run.last_sent_seq = sequence
                yield encode_event(CANCELLED_EVENT, sequence)
                break
            if was_paused:
                replay_remaining = run.queue.qsize() + 1
            if item is None:
                sequence += 1
                run.last_sent_seq = sequence
                yield encode_event("[DONE]", sequence)
                break

            sequence += 1
            run.last_sent_seq = sequence
            yield encode_event(item, sequence)
            # 暂停期间生产端仍在往队列里灌片段；恢复后若一口气 yield 完，浏览器
            # 会在同一帧把积压内容全部渲染出来。这里只在队列还有积压时留出间隔，
            # 让片段按节奏吐出，队列排空后自动恢复全速，正常流式不受影响。
            if isinstance(item, dict) and "delta" in item and replay_remaining > 0:
                replay_remaining -= 1
                if replay_remaining > 0:
                    await asyncio.sleep(STREAM_REPLAY_INTERVAL)
    finally:
        # 浏览器断开连接也会走这里：清理模型任务、移除 turn_id 并释放会话锁。
        if run.producer is not None and not run.producer.done():
            registry.cancel(run)
            run.producer.cancel()
        if run.producer is not None:
            await asyncio.gather(run.producer, return_exceptions=True)
        registry.finish(run, lock)