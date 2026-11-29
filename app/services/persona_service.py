"""角色领域：角色可见性、默认角色回退、会话角色快照绑定与增删改查。"""

from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.bot import AgentContext
from app.models import Conversation, Persona, User
from app.schemas.persona import PersonaCreate, PersonaOut, PersonaUpdate
from app.services.conversation_service import (
    conversation_messages,
    derive_title,
    thread_key,
)


def persona_prompt(persona: Persona) -> str:
    fields = [
        f"角色定位：{persona.role_definition.strip()}",
        f"语气：{persona.tone.strip()}",
    ]
    if persona.style_rules.strip():
        fields.append(f"回答风格：{persona.style_rules.strip()}")
    if persona.constraints.strip():
        fields.append(f"行为边界：{persona.constraints.strip()}")
    return "\n".join(fields)


def persona_snapshot(persona: Persona) -> dict:
    return {
        "id": persona.id,
        "owner_id": persona.owner_id,
        "name": persona.name,
        "role_definition": persona.role_definition,
        "tone": persona.tone,
        "style_rules": persona.style_rules,
        "constraints": persona.constraints,
        "prompt": persona_prompt(persona),
        "version": persona.version,
        "is_system": persona.is_system,
    }


def system_persona(db: Session) -> Persona:
    persona = db.execute(
        select(Persona).where(Persona.is_system.is_(True), Persona.name == "昔涟")
    ).scalar_one_or_none()
    if persona is None:
        raise HTTPException(status_code=500, detail="系统默认角色未初始化")
    return persona


def visible_persona(db: Session, user: User, persona_id: int) -> Persona:
    persona = db.execute(
        select(Persona).where(
            Persona.id == persona_id,
            (Persona.is_system.is_(True)) | (Persona.owner_id == user.id),
        )
    ).scalar_one_or_none()
    if persona is None:
        raise HTTPException(status_code=404, detail="角色不存在或无权使用")
    return persona


def persona_for_thread(
    db: Session, user: User, thread_id: str, preferred_persona_id: int | None = None
) -> tuple[str, str]:
    """读取会话快照；新会话回退到用户默认角色或系统角色。"""
    internal_thread_id = thread_key(user, thread_id)
    row = db.execute(
        select(Conversation).where(Conversation.thread_id == internal_thread_id)
    ).scalar_one_or_none()
    if row is not None and row.persona_snapshot:
        snapshot = row.persona_snapshot
        return str(snapshot.get("name", "昔涟")), str(snapshot.get("prompt", ""))

    if row is not None and row.persona_id is not None:
        persona = visible_persona(db, user, row.persona_id)
    else:
        persona = (
            visible_persona(db, user, preferred_persona_id)
            if preferred_persona_id else None
        )
    if persona is None and user.default_persona_id is not None:
        persona = visible_persona(db, user, user.default_persona_id)
    if persona is None:
        persona = system_persona(db)
    return persona.name, persona_prompt(persona)


def context_for_thread(
    db: Session, user: User, thread_id: str, preferred_persona_id: int | None = None
) -> AgentContext:
    name, prompt = persona_for_thread(db, user, thread_id, preferred_persona_id)
    return AgentContext(user_id=str(user.id), persona_name=name, persona_prompt=prompt)


def bind_persona_after_chat(
    db: Session,
    user: User,
    thread_id: str,
    state_snapshot=None,
    preferred_persona_id: int | None = None,
) -> None:
    """首次产生会话后固定角色快照；已有快照不被角色表更新覆盖。"""
    internal_thread_id = thread_key(user, thread_id)
    row = db.execute(
        select(Conversation).where(Conversation.thread_id == internal_thread_id)
    ).scalar_one_or_none()
    if row is not None and row.persona_snapshot:
        row.updated_at = datetime.now(timezone.utc)
        db.commit()
        return
    persona = None
    if row is not None and row.persona_id is not None:
        persona = visible_persona(db, user, row.persona_id)
    elif preferred_persona_id is not None:
        persona = visible_persona(db, user, preferred_persona_id)
    if persona is None:
        if user.default_persona_id is not None:
            persona = visible_persona(db, user, user.default_persona_id)
        if persona is None:
            persona = system_persona(db)
    snapshot_payload = persona_snapshot(persona)
    if row is None:
        row = Conversation(
            thread_id=internal_thread_id,
            owner_id=user.id,
            title=(
                derive_title(conversation_messages(state_snapshot))
                if state_snapshot is not None else "新会话"
            ),
            persona_id=persona.id,
            persona_version=persona.version,
            persona_snapshot=snapshot_payload,
        )
        db.add(row)
    else:
        if row.title == "新会话" and state_snapshot is not None:
            row.title = derive_title(conversation_messages(state_snapshot)) or row.title
        row.persona_id = persona.id
        row.persona_version = persona.version
        row.persona_snapshot = snapshot_payload
    db.commit()


def list_personas(db: Session, user: User) -> list[Persona]:
    """列出系统预设和当前用户自己的角色。"""
    return list(
        db.execute(
            select(Persona).where(
                (Persona.is_system.is_(True)) | (Persona.owner_id == user.id)
            ).order_by(Persona.is_system.desc(), Persona.updated_at.desc(), Persona.id)
        ).scalars().all()
    )


def create_persona(db: Session, user: User, payload: PersonaCreate) -> Persona:
    persona = Persona(owner_id=user.id, **payload.model_dump())
    db.add(persona)
    db.commit()
    db.refresh(persona)
    return persona


def update_persona(
    db: Session, user: User, persona_id: int, payload: PersonaUpdate
) -> Persona:
    persona = db.execute(
        select(Persona).where(Persona.id == persona_id, Persona.owner_id == user.id)
    ).scalar_one_or_none()
    if persona is None:
        raise HTTPException(status_code=404, detail="角色不存在或不可修改")
    for key, value in payload.model_dump().items():
        setattr(persona, key, value)
    persona.version += 1
    db.commit()
    db.refresh(persona)
    return persona


def delete_persona(db: Session, user: User, persona_id: int) -> None:
    persona = db.execute(
        select(Persona).where(Persona.id == persona_id, Persona.owner_id == user.id)
    ).scalar_one_or_none()
    if persona is None:
        raise HTTPException(status_code=404, detail="角色不存在或不可删除")
    if user.default_persona_id == persona.id:
        user.default_persona_id = None
    db.delete(persona)
    db.commit()


def set_default_persona(db: Session, user: User, persona_id: int | None) -> Persona | None:
    if persona_id is None:
        user.default_persona_id = None
        db.commit()
        return None
    persona = visible_persona(db, user, persona_id)
    user.default_persona_id = persona.id
    db.commit()
    return persona


def get_default_persona(db: Session, user: User) -> Persona:
    if user.default_persona_id is not None:
        return visible_persona(db, user, user.default_persona_id)
    return system_persona(db)


def get_conversation_persona(db: Session, user: User, thread_id: str):
    internal_thread_id = thread_key(user, thread_id)
    row = db.execute(
        select(Conversation).where(Conversation.thread_id == internal_thread_id)
    ).scalar_one_or_none()
    if row is None:
        if user.default_persona_id is not None:
            return visible_persona(db, user, user.default_persona_id)
        return system_persona(db)
    if row.persona_snapshot:
        snapshot = row.persona_snapshot
        persona_id = None
        if row.persona_id is not None:
            persona_id = db.execute(
                select(Persona.id).where(
                    Persona.id == row.persona_id,
                    (Persona.is_system.is_(True)) | (Persona.owner_id == user.id),
                )
            ).scalar_one_or_none()
        return PersonaOut(
            id=persona_id,
            owner_id=snapshot.get("owner_id"),
            name=snapshot.get("name", "已删除角色"),
            role_definition=snapshot.get("role_definition", ""),
            tone=snapshot.get("tone", ""),
            style_rules=snapshot.get("style_rules", ""),
            constraints=snapshot.get("constraints", ""),
            version=snapshot.get("version", 1),
            is_system=snapshot.get("is_system", False),
        )
    if row.persona_id is not None:
        return visible_persona(db, user, row.persona_id)
    if user.default_persona_id is not None:
        return visible_persona(db, user, user.default_persona_id)
    return system_persona(db)


def set_conversation_persona(
    db: Session, user: User, thread_id: str, persona_id: int
) -> Persona:
    persona = visible_persona(db, user, persona_id)
    internal_thread_id = thread_key(user, thread_id)
    row = db.execute(
        select(Conversation).where(
            Conversation.thread_id == internal_thread_id,
            Conversation.owner_id == user.id,
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    row.persona_id = persona.id
    row.persona_version = persona.version
    row.persona_snapshot = persona_snapshot(persona)
    db.commit()
    return persona