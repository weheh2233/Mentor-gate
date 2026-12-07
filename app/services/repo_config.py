"""账号仓库绑定的校验与存取（本地路径版）。

一个账号最多绑定一个仓库；路径必须位于 AGENT_CODE_REPO_PARENT 下
（为空时回落到 AGENT_CODE_REPO_ROOT，兼容旧的单仓库部署）。

这里只做路径与 Git 校验，权限判断由路由层传入当前 user_id 完成。
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.models import UserRepoConfig
from app.review.diff.git_diff import is_git_repo


class RepoConfigError(Exception):
    """仓库配置不合法；消息直接展示给用户。"""


def allowed_parent() -> Path | None:
    raw = settings.code_repo_parent.strip() or settings.code_repo_root.strip()
    return Path(raw).expanduser().resolve() if raw else None


def validate_repo_path(raw: str) -> Path:
    """校验并返回规范化后的绝对路径。"""
    if not raw or not raw.strip():
        raise RepoConfigError("仓库路径不能为空")

    path = Path(raw.strip()).expanduser()
    if not path.is_absolute():
        raise RepoConfigError("仓库路径必须是服务器上的绝对路径")

    resolved = path.resolve()
    parent = allowed_parent()
    if parent is None:
        raise RepoConfigError(
            "服务端未配置允许的仓库父目录（AGENT_CODE_REPO_PARENT）"
        )
    try:
        resolved.relative_to(parent)
    except ValueError as exc:
        raise RepoConfigError("仓库路径不在允许的目录内") from exc

    if not resolved.is_dir():
        raise RepoConfigError("仓库路径不存在或不是目录")
    if not is_git_repo(resolved):
        raise RepoConfigError("该路径不是 Git 仓库")
    return resolved


def get_user_repo(db: Session, user_id: int) -> UserRepoConfig | None:
    return db.get(UserRepoConfig, user_id)


def resolve_user_repo(db: Session, user_id: int) -> Path:
    """取当前账号绑定的仓库；每次读取都重新校验，防止目录被移动。"""
    row = get_user_repo(db, user_id)
    if row is None:
        raise RepoConfigError("当前账号尚未绑定仓库")
    return validate_repo_path(row.repo_path)


def save_user_repo(
    db: Session, user_id: int, raw_path: str, name: str | None = None,
) -> UserRepoConfig:
    path = validate_repo_path(raw_path)

    # 1 账号 1 仓库，同一个仓库也不允许被两个账号绑定。
    taken = (
        db.query(UserRepoConfig)
        .filter(
            UserRepoConfig.repo_path == str(path),
            UserRepoConfig.user_id != user_id,
        )
        .first()
    )
    if taken is not None:
        raise RepoConfigError("该仓库已被其他账号绑定")

    row = db.get(UserRepoConfig, user_id)
    if row is None:
        row = UserRepoConfig(user_id=user_id, repo_path=str(path))
    row.repo_path = str(path)
    row.repo_name = (name or path.name)[:200]
    db.add(row)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise RepoConfigError("仓库绑定冲突，请重试") from exc
    db.refresh(row)
    return row


def delete_user_repo(db: Session, user_id: int) -> bool:
    row = db.get(UserRepoConfig, user_id)
    if row is None:
        return False
    db.delete(row)
    db.commit()
    return True