"""会话相关接口：列表、搜索、详情、标题、元数据、删除。"""

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.database import get_db
from app.models import User
from app.schemas.conversation import (
    ConversationDetail,
    ConversationMetadataUpdate,
    ConversationSearchResult,
    ConversationSummary,
    ConversationTitle,
    ConversationTitleUpdate,
)
from app.services import conversation_service

router = APIRouter(tags=["conversations"])


@router.get("/conversations", response_model=list[ConversationSummary])
def list_conversations(
    request: Request,
    limit: int = Query(50, ge=1, le=100),
    current: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return conversation_service.list_conversations(
        db, current, request.app.state.agent, limit
    )


@router.get("/conversations/search", response_model=list[ConversationSearchResult])
def search_conversations(
    request: Request,
    q: str = Query(min_length=1, max_length=120),
    current: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return conversation_service.search_conversations(
        db, current, request.app.state.agent, q
    )


@router.get("/conversations/{thread_id}", response_model=ConversationDetail)
def get_conversation(
    thread_id: str,
    request: Request,
    current: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return conversation_service.get_conversation(
        db, current, request.app.state.agent, thread_id
    )


@router.patch("/conversations/{thread_id}", response_model=ConversationTitle)
@router.put(
    "/conversations/{thread_id}",
    response_model=ConversationTitle,
    include_in_schema=False,
)
def update_conversation_title(
    thread_id: str,
    payload: ConversationTitleUpdate,
    request: Request,
    current: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return conversation_service.rename_conversation(
        db, current, request.app.state.agent, thread_id, payload.title
    )


@router.patch("/conversations/{thread_id}/metadata")
@router.put("/conversations/{thread_id}/metadata", include_in_schema=False)
def update_conversation_metadata(
    thread_id: str,
    payload: ConversationMetadataUpdate,
    request: Request,
    current: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return conversation_service.update_metadata(
        db, current, request.app.state.agent, thread_id, payload
    )


@router.delete("/conversations/{thread_id}", status_code=204)
def delete_conversation(
    thread_id: str,
    request: Request,
    current: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    conversation_service.delete_conversation(
        db, current, request.app.state.agent, thread_id
    )