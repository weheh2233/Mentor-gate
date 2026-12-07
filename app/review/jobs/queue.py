"""审查任务队列：创建、领取、心跳、终态、stale 回收。

状态机：
    pending -> running -> succeeded
                       -> pending（attempts < max_attempts，重试）
                       -> failed（attempts >= max_attempts）
                       -> cancelled

worker 用 FOR UPDATE SKIP LOCKED 领取，多个进程不会抢同一条。
checkpoint_thread_id 固定为 review:{job_id}，和聊天 thread 隔离。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models import ReviewJob

STALE_ERROR = "worker 心跳超时，任务已回收"


def new_job_id() -> str:
    return uuid4().hex


def checkpoint_thread_id(job_id: str) -> str:
    return f"review:{job_id}"


def create_job(
    db: Session,
    *,
    user_id: int,
    repo_path: str,
    base: str,
    head: str,
    client_request_id: str | None = None,
) -> ReviewJob:
    job_id = new_job_id()
    job = ReviewJob(
        job_id=job_id,
        user_id=user_id,
        repo_path=repo_path,
        base=base,
        head=head,
        checkpoint_thread_id=checkpoint_thread_id(job_id),
        client_request_id=client_request_id,
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    return job


def get_job(db: Session, job_id: str) -> ReviewJob | None:
    return db.execute(
        select(ReviewJob).where(ReviewJob.job_id == job_id)
    ).scalar_one_or_none()


def find_active_job(
    db: Session, *, user_id: int, repo_path: str, base: str, head: str
) -> ReviewJob | None:
    """同一用户、同一范围已有活跃 job 时复用它，避免重复启动。"""
    return db.execute(
        select(ReviewJob)
        .where(
            ReviewJob.user_id == user_id,
            ReviewJob.repo_path == repo_path,
            ReviewJob.base == base,
            ReviewJob.head == head,
            ReviewJob.status.in_(("pending", "running")),
        )
        .order_by(ReviewJob.id.desc())
        .limit(1)
    ).scalar_one_or_none()


def list_jobs(db: Session, user_id: int, limit: int = 20) -> list[ReviewJob]:
    return list(
        db.execute(
            select(ReviewJob)
            .where(ReviewJob.user_id == user_id)
            .order_by(ReviewJob.created_at.desc(), ReviewJob.id.desc())
            .limit(limit)
        ).scalars()
    )


def find_by_client_request(
    db: Session, *, user_id: int, client_request_id: str | None
) -> ReviewJob | None:
    """同一前端请求重复提交时复用原 job。"""
    if not client_request_id:
        return None
    return db.execute(
        select(ReviewJob).where(
            ReviewJob.user_id == user_id,
            ReviewJob.client_request_id == client_request_id,
        )
    ).scalar_one_or_none()


def claim_next_job(db: Session, worker_id: str) -> ReviewJob | None:
    """原子领取一条 pending 任务；没有任务返回 None。"""
    job = db.execute(
        select(ReviewJob)
        .where(ReviewJob.status == "pending")
        .order_by(ReviewJob.id)
        .with_for_update(skip_locked=True)
        .limit(1)
    ).scalar_one_or_none()
    if job is None:
        return None

    now = datetime.now(UTC)
    job.status = "running"
    job.worker_id = worker_id
    job.attempts += 1
    job.started_at = now
    job.heartbeat_at = now
    db.commit()
    db.refresh(job)
    return job


def heartbeat(db: Session, job_id: str) -> None:
    """worker 每完成一个节点调用一次，供 stale 回收判断。"""
    db.execute(
        update(ReviewJob)
        .where(ReviewJob.job_id == job_id, ReviewJob.status == "running")
        .values(heartbeat_at=datetime.now(UTC))
    )
    db.commit()


def mark_succeeded(db: Session, job_id: str, report_dir: str) -> None:
    db.execute(
        update(ReviewJob)
        .where(ReviewJob.job_id == job_id)
        .values(
            status="succeeded",
            report_dir=report_dir,
            error=None,
            worker_id=None,
            finished_at=datetime.now(UTC),
        )
    )
    db.commit()


def mark_failed(
    db: Session, job_id: str, error: str, *, retryable: bool = True
) -> None:
    job = get_job(db, job_id)
    if job is None:
        return

    job.error = (error or "")[:2000]
    if retryable and job.attempts < job.max_attempts:
        job.status = "pending"
        job.started_at = None
        job.heartbeat_at = None
        job.worker_id = None
    else:
        job.status = "failed"
        job.finished_at = datetime.now(UTC)
        job.worker_id = None
    db.commit()


def mark_cancelled(db: Session, job_id: str) -> None:
    db.execute(
        update(ReviewJob)
        .where(ReviewJob.job_id == job_id)
        .values(
            status="cancelled",
            worker_id=None,
            finished_at=datetime.now(UTC),
        )
    )
    db.commit()


def reclaim_stale(db: Session, timeout_seconds: int = 1800) -> int:
    """回收心跳超时的 running 任务。

    - attempts 已达上限 -> failed
    - 否则 -> pending，等待重新 claim
    """
    now = datetime.now(UTC)
    cutoff = now - timedelta(seconds=timeout_seconds)
    stale = (
        ReviewJob.status == "running",
        ReviewJob.heartbeat_at.is_not(None),
        ReviewJob.heartbeat_at < cutoff,
    )

    failed = db.execute(
        update(ReviewJob)
        .where(*stale, ReviewJob.attempts >= ReviewJob.max_attempts)
        .values(
            status="failed",
            finished_at=now,
            error=STALE_ERROR,
            worker_id=None,
        )
    )
    retried = db.execute(
        update(ReviewJob)
        .where(*stale, ReviewJob.attempts < ReviewJob.max_attempts)
        .values(
            status="pending",
            started_at=None,
            heartbeat_at=None,
            worker_id=None,
            error=STALE_ERROR,
        )
    )
    db.commit()
    return int(getattr(failed, "rowcount", 0) or 0) + int(
        getattr(retried, "rowcount", 0) or 0
    )