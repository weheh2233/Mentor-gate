"""审查 job 的提交逻辑：仓库/ref 校验 + 幂等复用。

路由和 chat tool 共用这一层，避免把同一套校验写两遍。
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.models import ReviewJob
from app.review.jobs import queue as jobs
from app.review.diff.git_diff import resolve_commit
from app.services.repo_config import resolve_user_repo, validate_repo_path


def submit_job(
    db: Session,
    *,
    user_id: int,
    repo: str | None,
    base: str,
    head: str,
    client_request_id: str | None = None,
) -> ReviewJob:
    bound = resolve_user_repo(db, user_id)

    if repo:
        path = validate_repo_path(repo)
        if path != bound:
            raise PermissionError("只能审查当前账号绑定的仓库")
    else:
        path = bound

    base_sha = resolve_commit(path, base)
    head_sha = resolve_commit(path, head)
    if base_sha == head_sha:
        raise ValueError("base 和 head 相同")

    if client_request_id:
        existing = jobs.find_by_client_request(
            db, user_id=user_id, client_request_id=client_request_id
        )
        if existing is not None:
            return existing

    existing = jobs.find_active_job(
        db,
        user_id=user_id,
        repo_path=str(path),
        base=base_sha,
        head=head_sha,
    )
    if existing is not None:
        return existing

    return jobs.create_job(
        db,
        user_id=user_id,
        repo_path=str(path),
        base=base_sha,
        head=head_sha,
        client_request_id=client_request_id,
    )