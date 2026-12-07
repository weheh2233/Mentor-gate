"""聊天接口：同步对话、HITL 恢复、SSE 流式、生成任务暂停/恢复/取消。"""

import asyncio
import json
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from langchain_core.messages import ToolMessage
from langgraph.types import Command
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.config import settings
from app.database import get_db
from app.llm.model_settings import (
    agent_for_connection,
    load_connection,
    mark_used,
    model_error_message,
)
from app.models import User
from app.runtime.chat_streams import ChatRun
from app.schemas.chat import ChatRequest, ResumeRequest
from app.services import chat_service
from app.services.chat_stream_service import run_producer, stream_events
from app.services.persona_service import bind_persona_after_chat, context_for_thread

router = APIRouter(tags=["chat"])


def _review_job_id(state) -> str | None:
    """从最近的 release_review ToolMessage 里取 job_id。"""
    for message in reversed((state.values.get("messages") if state else None) or []):
        if isinstance(message, ToolMessage) and message.name == "release_review":
            try:
                return json.loads(message.content).get("job_id")
            except (TypeError, ValueError):
                return None
    return None


@router.post("/chat")
async def chat(
    req: ChatRequest,
    request: Request,
    current: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    payload = {"messages": [chat_service.timed_user_message(req.message, req.images)]}
    config = chat_service.build_chat_config(
        current, req.thread_id, run_name="ai-bot-chat", tags=["chat"]
    )
    connection = await asyncio.to_thread(load_connection, current.id)
    context = await asyncio.to_thread(
        context_for_thread, db, current, req.thread_id, req.persona_id
    )
    lock = await request.app.state.chat_streams.acquire_conversation(
        current.id, req.thread_id
    )
    try:
        async with agent_for_connection(request.app, connection) as agent:
            # 配额依赖本轮 agent 的 checkpoint，必须在 agent 建立之后才能查。
            if req.images:
                snapshot = await agent.aget_state(config)
                current_count = chat_service.count_images_in_state(snapshot)
                if current_count + len(req.images) > settings.max_images_per_thread:
                    raise HTTPException(
                        422,
                        f"本会话最多 {settings.max_images_per_thread} 张图片，"
                        f"当前已有 {current_count} 张，请新建会话",
                    )
            start_time = time.perf_counter()
            result = await agent.ainvoke(payload, config, context=context)
            await asyncio.to_thread(mark_used, current.id, connection)
            state = await agent.aget_state(config)
            await asyncio.to_thread(
                bind_persona_after_chat, db, current, req.thread_id, state, req.persona_id,
            )

            pending = chat_service.interrupt_payload(result)
            if pending:
                return JSONResponse(pending, status_code=202)
            elapsed = round(time.perf_counter() - start_time, 2)
            await chat_service.store_assistant_timing(agent, config, elapsed)
            return {
                "reply": result["messages"][-1].content,
                "elapsed": elapsed,
                "review_job_id": _review_job_id(state),
            }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(502, model_error_message(exc)) from None
    finally:
        lock.release()


@router.post("/chat/resume")
async def chat_resume(
    req: ResumeRequest,
    request: Request,
    current: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    config = chat_service.build_chat_config(
        current, req.thread_id,
        run_name="ai-bot-chat-resume", tags=["chat", "human-in-the-loop"],
    )
    connection = await asyncio.to_thread(load_connection, current.id)
    context = await asyncio.to_thread(
        context_for_thread, db, current, req.thread_id
    )
    lock = await request.app.state.chat_streams.acquire_conversation(
        current.id, req.thread_id
    )
    try:
        async with agent_for_connection(request.app, connection) as agent:
            start_time = time.perf_counter()
            result = await agent.ainvoke(
                Command(resume={"decisions": req.decisions}), config, context=context,
            )
            await asyncio.to_thread(mark_used, current.id, connection)
            state = await agent.aget_state(config)
            await asyncio.to_thread(
                bind_persona_after_chat, db, current, req.thread_id, state
            )

            pending = chat_service.interrupt_payload(result)
            if pending:
                return JSONResponse(pending, status_code=202)
            elapsed = round(time.perf_counter() - start_time, 2)
            await chat_service.store_assistant_timing(agent, config, elapsed)
            return {
                "reply": result["messages"][-1].content,
                "elapsed": elapsed,
                "review_job_id": _review_job_id(state),
            }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(502, model_error_message(exc)) from None
    finally:
        lock.release()


@router.post("/chat/stream")
def chat_stream(
    req: ChatRequest,
    request: Request,
    current: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    # 在请求开始时读一次快照。设置中途改变，也不会更换正在生成的模型。
    connection = load_connection(current.id)
    config = chat_service.build_chat_config(
        current,
        req.thread_id,
        run_name="ai-bot-chat-regenerate" if req.regenerate else "ai-bot-chat-stream",
        tags=["chat", "stream", *(["regenerate"] if req.regenerate else [])],
    )
    context = context_for_thread(db, current, req.thread_id, req.persona_id)
    turn_id = req.turn_id or uuid.uuid4().hex
    run = ChatRun(user_id=current.id, thread_id=req.thread_id, turn_id=turn_id)
    registry = request.app.state.chat_streams
    try:
        registry.register(run)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    produce_kwargs = {
        "run": run,
        "config": config,
        "context": context,
        "req": req,
        "current": current,
        "connection": connection,
        "db": db,
    }
    return StreamingResponse(
        stream_events(
            run,
            registry,
            turn_id,
            lambda: run_producer(request.app, connection, run, produce_kwargs),
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/chat/turns/{turn_id}/pause")
async def pause_chat_turn(
    turn_id: str,
    request: Request,
    current: User = Depends(get_current_user),
):
    run = request.app.state.chat_streams.get(current.id, turn_id)
    if run is None:
        raise HTTPException(status_code=404, detail="生成任务不存在或已结束")
    return request.app.state.chat_streams.pause(run)


@router.post("/chat/turns/{turn_id}/resume")
async def resume_chat_turn(
    turn_id: str,
    request: Request,
    current: User = Depends(get_current_user),
):
    run = request.app.state.chat_streams.get(current.id, turn_id)
    if run is None:
        raise HTTPException(status_code=404, detail="生成任务不存在或已结束")
    return request.app.state.chat_streams.resume(run)


@router.post("/chat/turns/{turn_id}/cancel")
async def cancel_chat_turn(
    turn_id: str,
    request: Request,
    current: User = Depends(get_current_user),
):
    run = request.app.state.chat_streams.get(current.id, turn_id)
    if run is None:
        raise HTTPException(status_code=404, detail="生成任务不存在或已结束")
    return request.app.state.chat_streams.cancel(run)