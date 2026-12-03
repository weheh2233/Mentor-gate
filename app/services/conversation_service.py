"""会话领域：thread 标识、checkpoint 消息重建、标题与元数据、列表/搜索/删除。"""

import unicodedata
from datetime import datetime

from fastapi import HTTPException
from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Conversation, User
from app.schemas.conversation import (
    ConversationDetail,
    ConversationMessage,
    ConversationMetadataUpdate,
    ConversationSearchResult,
    ConversationSummary,
    ConversationTitle,
)
from app.services.conversation_search import sync_title_terms


def thread_key(user: User, thread_id: str) -> str:
    """会话隔离：checkpointer 只按 thread_id 隔离，不认用户。若直接用客户端传来的
    thread_id，任何人传相同值即可读到他人会话历史。这里用 user_id 前缀绑定，
    让不同用户的同名 thread_id 落到不同的实际存储键。
    """
    return f"user-{user.id}:{thread_id}"


def thread_prefix(user: User) -> str:
    """当前用户全部内部 thread_id 的公共前缀。"""
    return f"user-{user.id}:"


def thread_config(user: User, thread_id: str) -> dict:
    """只带 storage key 的最简 config，用于读取 state。"""
    return {"configurable": {"thread_id": thread_key(user, thread_id)}}


def content_text(content) -> str:
    """把 LangChain 的字符串或内容块转换成适合历史记录展示的纯文本。"""
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""

    parts: list[str] = []
    for block in content:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict) and block.get("type") == "text":
            parts.append(str(block.get("text", "")))
    return "".join(parts).strip()


def extract_images(content) -> list[str]:
    """从内容块中提取图片 data URLs。"""
    if not isinstance(content, list):
        return []

    images = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "image_url":
            url = block.get("image_url", {}).get("url")
            if url:
                images.append(url)
    return images


def conversation_messages(
    snapshot, timestamp: datetime | None = None
) -> list[ConversationMessage]:
    return conversation_messages_from_list(
        snapshot.values.get("messages", []), timestamp=timestamp
    )


def conversation_messages_from_list(
    raw_messages, timestamp: datetime | None = None
) -> list[ConversationMessage]:
    messages: list[ConversationMessage] = []
    for message in raw_messages:
        if isinstance(message, HumanMessage):
            # SummarizationMiddleware 把摘要以 HumanMessage 形式插进历史，它不是用户
            # 说的话，不能出现在会话记录里。
            if message.additional_kwargs.get("lc_source") == "summarization":
                continue
            role = "user"
        elif isinstance(message, AIMessage):
            role = "assistant"
        else:
            continue

        content = content_text(message.content)
        images = extract_images(message.content) if role == "user" else None
        if content or images:
            stored_timestamp = message.additional_kwargs.get("timestamp", timestamp)
            stored_elapsed = message.additional_kwargs.get("elapsed")
            messages.append(
                ConversationMessage(
                    role=role,
                    content=content or "[图片]",
                    images=images,
                    timestamp=stored_timestamp,
                    elapsed=stored_elapsed if role == "assistant" else None,
                )
            )
    return messages


def history_message_key(message) -> str:
    """给 checkpoint 历史中的消息生成稳定去重键。"""
    message_id = getattr(message, "id", None)
    if message_id:
        return f"id:{message_id}"
    # LangChain 正常会给消息分配 id；这个回退主要兼容旧 checkpoint 或测试快照。
    return "fallback:" + repr(
        (
            type(message).__name__,
            getattr(message, "content", None),
            getattr(message, "additional_kwargs", {}).get("timestamp"),
        )
    )


def summary_fingerprint(messages) -> tuple:
    """返回当前摘要消息的指纹，用来区分摘要压缩和普通删除。"""
    return tuple(
        (
            history_message_key(message),
            repr(getattr(message, "content", None)),
        )
        for message in messages
        if isinstance(message, HumanMessage)
        and message.additional_kwargs.get("lc_source") == "summarization"
    )


def conversation_messages_from_history(
    agent, config: dict, snapshot, timestamp: datetime | None = None
) -> list[ConversationMessage]:
    """从 checkpoint 历史重建完整展示记录，不改变模型实际使用的 state。

    SummarizationMiddleware 会从最新 state 移除旧消息，但摘要前的 checkpoint 仍然
    保留它们。这里按时间顺序合并各个 state；摘要造成的移除保留，重新生成等显式
    删除则按 state 的差异生效，避免把用户已经删掉的消息恢复出来。
    """
    try:
        snapshots = list(agent.get_state_history(config))
    except Exception:  # noqa: BLE001 - 历史读取失败时回退到当前 state，保证接口可用
        # 历史查询失败时仍返回当前 state，不能让会话详情接口整体不可用。
        return conversation_messages(snapshot, timestamp=timestamp)

    if not snapshots:
        return conversation_messages(snapshot, timestamp=timestamp)

    messages_by_key: dict[str, object] = {}
    ordered_keys: list[str] = []
    deleted_keys: set[str] = set()
    previous_keys: set[str] = set()
    previous_summary: tuple = ()

    # get_state_history 按最新到最旧返回，展示历史需要反过来处理。
    for history_snapshot in reversed(snapshots):
        raw_messages = list(history_snapshot.values.get("messages", []))
        current_keys = {history_message_key(message) for message in raw_messages}
        current_summary = summary_fingerprint(raw_messages)

        # 新增或更新摘要时，消失的消息是“被压缩”，不能视为用户删除。
        summary_changed = bool(current_summary) and current_summary != previous_summary
        if previous_keys and not summary_changed:
            deleted_keys.update(previous_keys - current_keys)

        for message in raw_messages:
            key = history_message_key(message)
            if key not in ordered_keys:
                ordered_keys.append(key)
            # 后续 checkpoint 可能补充 elapsed/timestamp，使用最新版本的消息对象。
            messages_by_key[key] = message

        previous_keys = current_keys
        previous_summary = current_summary

    merged_messages = [
        messages_by_key[key]
        for key in ordered_keys
        if key not in deleted_keys
    ]
    return conversation_messages_from_list(merged_messages, timestamp=timestamp)


def snapshot_interrupt_payload(snapshot) -> dict | None:
    """从已持久化的 Agent 状态中提取尚未处理的人工审批。"""
    for task in snapshot.tasks:
        if task.interrupts:
            value = task.interrupts[0].value
            return {
                "status": "awaiting_approval",
                "action_requests": value["action_requests"],
                "review_configs": value["review_configs"],
            }
    return None


def short_text(value: str, limit: int) -> str:
    value = " ".join(value.split())
    return value if len(value) <= limit else f"{value[:limit]}…"


def conversation_summary(
    thread_id: str,
    updated_at: datetime,
    snapshot,
    title: str,
    conversation: Conversation | None = None,
    messages: list[ConversationMessage] | None = None,
) -> ConversationSummary:
    messages = messages if messages is not None else conversation_messages(snapshot)
    preview = messages[-1].content if messages else "这个会话还没有可展示的消息"
    return ConversationSummary(
        thread_id=thread_id,
        title=title,
        preview=short_text(preview, 80),
        message_count=len(messages),
        updated_at=updated_at,
        awaiting_approval=snapshot_interrupt_payload(snapshot) is not None,
        is_favorite=conversation.is_favorite if conversation is not None else False,
        tags=(conversation.tags or []) if conversation is not None else [],
    )


def derive_title(messages: list[ConversationMessage]) -> str | None:
    first_user = next((item.content for item in messages if item.role == "user"), "")
    return short_text(first_user, 36) or None


def fixed_title(db: Session, thread_id: str, internal_thread_id: str, owner_id: int,
               snapshot, messages: list[ConversationMessage] | None = None) -> Conversation | None:
    """返回会话标题，首次出现用户消息时派生并落库固定。

    之后只读不再改写，避免历史压缩把首条用户消息挤出 state 后标题漂移。
    thread_id 是去前缀的对外 id，用于返回；internal 是带用户前缀的存储 id。
    """
    row = db.execute(
        select(Conversation).where(Conversation.thread_id == internal_thread_id)
    ).scalar_one_or_none()
    if row is not None:
        if sync_title_terms(db, row):
            db.commit()
        return row

    title = derive_title(
        messages if messages is not None else conversation_messages(snapshot)
    )
    if title is None:
        # 还没有用户消息（例如仅存在中断），此时不固定标题，等有消息再定
        return None
    row = Conversation(thread_id=internal_thread_id, owner_id=owner_id, title=title)
    db.add(row)
    try:
        db.flush()
        sync_title_terms(db, row)
        db.commit()
    except IntegrityError:
        # 并发下另一个请求已插入同一会话，回滚后读回既有标题
        db.rollback()
        row = db.execute(
            select(Conversation).where(Conversation.thread_id == internal_thread_id)
        ).scalar_one()
        if sync_title_terms(db, row):
            db.commit()
    return row


def conversation_search_text(snapshot) -> str:
    """把会话中的用户/助手文本拼成可搜索字符串（忽略图片占位和工具消息）。"""
    parts: list[str] = []
    for message in snapshot.values.get("messages", []):
        if not isinstance(message, (HumanMessage, AIMessage)):
            continue
        text_content = content_text(message.content)
        if text_content and text_content != "[图片]":
            parts.append(text_content)
    return "\n".join(parts)


def search_snippet(text: str, query: str, width: int = 40) -> str:
    """截取命中位置前后的文本，作为搜索结果预览。"""
    index = text.casefold().find(query)
    if index < 0:
        return ""
    start = max(0, index - width)
    end = min(len(text), index + len(query) + width)
    snippet = " ".join(text[start:end].split())
    return f"{'…' if start > 0 else ''}{snippet}{'…' if end < len(text) else ''}"


_LATEST_CHECKPOINTS_SQL = """
SELECT thread_id, updated_at
FROM (
    SELECT DISTINCT ON (thread_id)
        thread_id,
        CAST(checkpoint ->> 'ts' AS timestamptz) AS updated_at
    FROM checkpoints
    WHERE thread_id LIKE :thread_pattern
      AND checkpoint_ns = ''
    ORDER BY thread_id, checkpoint_id DESC
) AS latest
ORDER BY updated_at DESC
LIMIT :limit
"""


def list_conversations(
    db: Session, user: User, agent, limit: int = 50
) -> list[ConversationSummary]:
    """列出当前用户有 checkpoint 的会话，最近更新的排在前面。"""
    internal_prefix = thread_prefix(user)
    rows = db.execute(
        text(_LATEST_CHECKPOINTS_SQL),
        {"thread_pattern": f"{internal_prefix}%", "limit": limit},
    ).all()

    conversations: list[ConversationSummary] = []
    for internal_thread_id, updated_at in rows:
        thread_id = internal_thread_id.removeprefix(internal_prefix)
        config = thread_config(user, thread_id)
        snapshot = agent.get_state(config)
        messages = conversation_messages_from_history(
            agent, config, snapshot, timestamp=updated_at
        )
        conversation = fixed_title(
            db, thread_id, internal_thread_id, user.id, snapshot, messages
        )
        conversations.append(
            conversation_summary(
                thread_id, updated_at, snapshot,
                conversation.title if conversation is not None else "新会话",
                conversation,
                messages,
            )
        )
    return conversations


def search_conversations(
    db: Session, user: User, agent, q: str
) -> list[ConversationSearchResult]:
    """按标题和聊天内容搜索当前用户的会话（最近 100 个）。

    标题走子串匹配，天然支持单字；内容扫描当前用户最近会话的 checkpoint，
    忽略图片占位和工具消息。当前规模下足够快，会话量增大后应改为全文索引表。
    """
    normalized_query = unicodedata.normalize("NFKC", q).casefold().strip()
    if not normalized_query:
        return []

    internal_prefix = thread_prefix(user)
    rows = db.execute(
        text(_LATEST_CHECKPOINTS_SQL),
        {"thread_pattern": f"{internal_prefix}%", "limit": 100},
    ).all()

    # 标题单独查一遍：不依赖分词，单字和多字都能命中。
    title_rows = db.execute(
        select(Conversation).where(
            Conversation.owner_id == user.id,
            func.lower(Conversation.title).contains(normalized_query, autoescape=True),
        )
    ).scalars().all()
    title_hits = {row.thread_id for row in title_rows}

    matched: dict[str, dict] = {}
    for internal_thread_id, updated_at in rows:
        thread_id = internal_thread_id.removeprefix(internal_prefix)
        if internal_thread_id in title_hits:
            matched[thread_id] = {"updated_at": updated_at, "snippet": ""}
            continue
        config = thread_config(user, thread_id)
        try:
            snapshot = agent.get_state(config)
        except Exception:  # noqa: BLE001 - 单个会话读取失败不应拖垮整个搜索
            continue
        searchable = conversation_search_text(snapshot)
        if normalized_query in searchable.casefold():
            matched[thread_id] = {
                "updated_at": updated_at,
                "snippet": search_snippet(searchable, normalized_query),
            }

    results = []
    ordered = sorted(
        matched.items(), key=lambda item: item[1]["updated_at"], reverse=True
    )
    for thread_id, info in ordered[:50]:
        config = thread_config(user, thread_id)
        updated_at = info["updated_at"]
        snapshot = agent.get_state(config)
        messages = conversation_messages_from_history(
            agent, config, snapshot, timestamp=updated_at
        )
        conversation = fixed_title(
            db, thread_id, f"{internal_prefix}{thread_id}",
            user.id, snapshot, messages,
        )
        summary = conversation_summary(
            thread_id, updated_at, snapshot,
            conversation.title if conversation is not None else "新会话",
            conversation, messages,
        )
        if info["snippet"]:
            summary = summary.model_copy(update={"preview": info["snippet"]})
        results.append(ConversationSearchResult(**summary.model_dump()))
    return results


def get_conversation(
    db: Session, user: User, agent, thread_id: str
) -> ConversationDetail:
    """读取当前用户的一条会话；客户端只能使用去掉用户前缀的 thread_id。"""
    internal_thread_id = thread_key(user, thread_id)
    updated_at = db.execute(
        text(
            """
            SELECT CAST(checkpoint ->> 'ts' AS timestamptz)
            FROM checkpoints
            WHERE thread_id = :thread_id
              AND checkpoint_ns = ''
            ORDER BY checkpoint_id DESC
            LIMIT 1
            """
        ),
        {"thread_id": internal_thread_id},
    ).scalar_one_or_none()
    if updated_at is None:
        raise HTTPException(status_code=404, detail="会话不存在")

    config = thread_config(user, thread_id)
    snapshot = agent.get_state(config)
    messages = conversation_messages_from_history(
        agent, config, snapshot, timestamp=updated_at
    )
    conversation = fixed_title(
        db, thread_id, internal_thread_id, user.id, snapshot, messages
    )
    title = conversation.title if conversation is not None else "新会话"
    summary = conversation_summary(
        thread_id, updated_at, snapshot, title, conversation, messages
    )
    pending = snapshot_interrupt_payload(snapshot) or {}
    return ConversationDetail(
        **summary.model_dump(),
        # 新消息从 additional_kwargs 读取逐条时间；旧 checkpoint 没有该字段时，
        # 回退到会话最新 checkpoint 时间，兼容已有历史数据。
        messages=messages,
        action_requests=pending.get("action_requests", []),
        review_configs=pending.get("review_configs", []),
    )


def rename_conversation(
    db: Session, user: User, agent, thread_id: str, title: str
) -> ConversationTitle:
    """修改当前用户的一条会话标题；不改变 checkpoint 或消息内容。"""
    title = title.strip()
    if not title:
        raise HTTPException(status_code=422, detail="会话标题不能为空")

    internal_thread_id = thread_key(user, thread_id)
    conversation = db.execute(
        select(Conversation).where(
            Conversation.thread_id == internal_thread_id,
            Conversation.owner_id == user.id,
        )
    ).scalar_one_or_none()
    if conversation is None:
        checkpoint_exists = db.execute(
            text(
                """
                SELECT 1
                FROM checkpoints
                WHERE thread_id = :thread_id AND checkpoint_ns = ''
                LIMIT 1
                """
            ),
            {"thread_id": internal_thread_id},
        ).scalar_one_or_none()
        if checkpoint_exists is None:
            raise HTTPException(status_code=404, detail="会话不存在")
        snapshot = agent.get_state(thread_config(user, thread_id))
        fixed_title(db, thread_id, internal_thread_id, user.id, snapshot)
        conversation = db.execute(
            select(Conversation).where(
                Conversation.thread_id == internal_thread_id,
                Conversation.owner_id == user.id,
            )
        ).scalar_one_or_none()
        if conversation is None:
            raise HTTPException(status_code=404, detail="会话不存在")

    conversation.title = title
    sync_title_terms(db, conversation)
    db.commit()
    return ConversationTitle(thread_id=thread_id, title=title)


def update_metadata(
    db: Session, user: User, agent, thread_id: str, payload: ConversationMetadataUpdate
) -> dict:
    changes = payload.model_dump(exclude_unset=True)
    if not changes or all(value is None for value in changes.values()):
        raise HTTPException(status_code=422, detail="请至少提供一个会话属性")
    if payload.tags is not None:
        tags = [tag.strip() for tag in payload.tags]
        if any(not tag or len(tag) > 24 for tag in tags):
            raise HTTPException(status_code=422, detail="标签长度需为 1 到 24 个字符")
        changes["tags"] = list(dict.fromkeys(tags))

    internal_thread_id = thread_key(user, thread_id)
    conversation = db.execute(
        select(Conversation).where(
            Conversation.thread_id == internal_thread_id,
            Conversation.owner_id == user.id,
        )
    ).scalar_one_or_none()
    if conversation is None:
        checkpoint_exists = db.execute(
            text(
                "SELECT 1 FROM checkpoints WHERE thread_id = :thread_id "
                "AND checkpoint_ns = '' LIMIT 1"
            ),
            {"thread_id": internal_thread_id},
        ).scalar_one_or_none()
        if checkpoint_exists is None:
            raise HTTPException(status_code=404, detail="会话不存在")
        snapshot = agent.get_state(thread_config(user, thread_id))
        conversation = fixed_title(
            db, thread_id, internal_thread_id, user.id, snapshot
        )
    if conversation is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    for field, value in changes.items():
        setattr(conversation, field, value)
    db.commit()
    return {
        "thread_id": thread_id,
        "is_favorite": conversation.is_favorite,
        "tags": conversation.tags,
    }


def delete_conversation(db: Session, user: User, agent, thread_id: str) -> None:
    """删除当前用户的一条会话（清空其全部 checkpoint）。"""
    internal_thread_id = thread_key(user, thread_id)
    # 用户前缀绑定 thread_id，因此这里天然只能命中当前用户的会话。
    exists = db.execute(
        text(
            """
            SELECT 1 FROM checkpoints
            WHERE thread_id = :thread_id AND checkpoint_ns = ''
            LIMIT 1
            """
        ),
        {"thread_id": internal_thread_id},
    ).scalar_one_or_none()
    if exists is None:
        raise HTTPException(status_code=404, detail="会话不存在")

    agent.checkpointer.delete_thread(internal_thread_id)
    # 会话元数据（固定标题）随会话一并清除
    db.execute(
        text("DELETE FROM conversations WHERE thread_id = :thread_id"),
        {"thread_id": internal_thread_id},
    )
    db.commit()