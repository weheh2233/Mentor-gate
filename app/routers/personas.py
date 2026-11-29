"""角色相关接口：角色 CRUD、默认角色、会话角色。"""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.database import get_db
from app.models import User
from app.schemas.persona import (
    ConversationPersonaUpdate,
    DefaultPersonaUpdate,
    PersonaCreate,
    PersonaOut,
    PersonaUpdate,
)
from app.services import persona_service

router = APIRouter(tags=["personas"])


@router.get("/personas", response_model=list[PersonaOut])
def list_personas(
    current: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return persona_service.list_personas(db, current)


@router.post("/personas", response_model=PersonaOut, status_code=201)
def create_persona(
    payload: PersonaCreate,
    current: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return persona_service.create_persona(db, current, payload)


@router.patch("/personas/{persona_id}", response_model=PersonaOut)
@router.put("/personas/{persona_id}", response_model=PersonaOut, include_in_schema=False)
def update_persona(
    persona_id: int,
    payload: PersonaUpdate,
    current: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return persona_service.update_persona(db, current, persona_id, payload)


@router.delete("/personas/{persona_id}", status_code=204)
def delete_persona(
    persona_id: int,
    current: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    persona_service.delete_persona(db, current, persona_id)


@router.patch("/users/me/default-persona", response_model=PersonaOut | None)
@router.put(
    "/users/me/default-persona",
    response_model=PersonaOut | None,
    include_in_schema=False,
)
def update_default_persona(
    payload: DefaultPersonaUpdate,
    current: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return persona_service.set_default_persona(db, current, payload.persona_id)


@router.get("/users/me/default-persona", response_model=PersonaOut)
def get_default_persona(
    current: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return persona_service.get_default_persona(db, current)


@router.get("/conversations/{thread_id}/persona", response_model=PersonaOut)
def get_conversation_persona(
    thread_id: str,
    current: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return persona_service.get_conversation_persona(db, current, thread_id)


@router.patch("/conversations/{thread_id}/persona", response_model=PersonaOut)
@router.put(
    "/conversations/{thread_id}/persona",
    response_model=PersonaOut,
    include_in_schema=False,
)
def update_conversation_persona(
    thread_id: str,
    payload: ConversationPersonaUpdate,
    current: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return persona_service.set_conversation_persona(db, current, thread_id, payload.persona_id)