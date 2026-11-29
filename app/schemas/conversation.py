from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class ConversationMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str
    images: list[str] | None = None
    timestamp: datetime | None = None
    elapsed: float | None = None


class ConversationSummary(BaseModel):
    thread_id: str
    title: str
    preview: str
    message_count: int
    updated_at: datetime
    awaiting_approval: bool
    is_favorite: bool = False
    tags: list[str] = Field(default_factory=list)


class ConversationSearchResult(BaseModel):
    thread_id: str
    title: str
    preview: str
    message_count: int
    updated_at: datetime
    awaiting_approval: bool
    is_favorite: bool
    tags: list[str]


class ConversationMetadataUpdate(BaseModel):
    is_favorite: bool | None = None
    tags: list[str] | None = Field(default=None, max_length=8)


class ConversationDetail(ConversationSummary):
    messages: list[ConversationMessage]
    action_requests: list[dict] = Field(default_factory=list)
    review_configs: list[dict] = Field(default_factory=list)


class ConversationTitleUpdate(BaseModel):
    title: str = Field(min_length=1, max_length=255)


class ConversationTitle(BaseModel):
    thread_id: str
    title: str