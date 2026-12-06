"""轻量设置接口。业务数据库仍用同步 Session，耗时测试连接单独异步执行。"""

import asyncio

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.database import SessionLocal, get_db
from app.llm import model_settings
from app.models import User, UserModelConfig
from app.services.repo_config import (
    RepoConfigError,
    delete_user_repo,
    get_user_repo,
    save_user_repo,
)

router = APIRouter(prefix="/settings", tags=["settings"])


class ModelConfigInput(BaseModel):
    base_url: str = Field(min_length=1, max_length=512)
    model_name: str = Field(min_length=1, max_length=200)
    api_key: SecretStr | None = Field(default=None, max_length=4096)


class RepoConfigInput(BaseModel):
    path: str = Field(min_length=1, max_length=1024)
    name: str | None = Field(default=None, max_length=200)


def _repo_status(row) -> dict:
    return {
        "configured": row is not None,
        "repo_path": row.repo_path if row else None,
        "repo_name": row.repo_name if row else None,
    }


def _resolve(db, user_id, body):
    key = body.api_key.get_secret_value() if body.api_key is not None else None
    return model_settings.resolve_input(db, user_id, body.base_url, body.model_name, key)


@router.get("/model")
def get_model_config(current: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return model_settings.config_status(db, current.id)


@router.put("/model")
def put_model_config(body: ModelConfigInput, current: User = Depends(get_current_user),
                     db: Session = Depends(get_db)):
    connection = _resolve(db, current.id, body)
    return model_settings.save_config(db, current.id, connection)


@router.delete("/model")
def delete_model_config(current: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = db.get(UserModelConfig, current.id)
    if row is not None:
        db.delete(row)
        db.commit()
    return model_settings.config_status(db, current.id)


@router.post("/model/test")
async def test_model_config(body: ModelConfigInput, current: User = Depends(get_current_user)):
    def load():
        with SessionLocal() as db:
            return _resolve(db, current.id, body)

    connection = await asyncio.to_thread(load)
    await model_settings.test_connection(connection)
    return {"ok": True, "message": "连接成功（短文本请求；未保存配置）"}


@router.get("/repo")
def get_repo_config(
    current: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return _repo_status(get_user_repo(db, current.id))


@router.put("/repo")
def put_repo_config(
    body: RepoConfigInput,
    current: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        row = save_user_repo(db, current.id, body.path, body.name)
    except RepoConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _repo_status(row)


@router.delete("/repo")
def delete_repo_config(
    current: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    removed = delete_user_repo(db, current.id)
    return {"configured": False, "removed": removed}
