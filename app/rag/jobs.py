"""Postgres 入库任务队列。

状态机：
    pending -> running -> succeeded
                       -> pending（attempts < max_attempts，重试）
                       -> failed（attempts >= max_attempts）

worker 用 `FOR UPDATE SKIP LOCKED` 领取任务，多个 worker 不会抢同一条。
"""

from __future__ import annotations

import os
import socket
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models import IngestionJob

STALE_ERROR = "worker 超时，任务已回收"


def new_worker_id() -> str:
    """worker 标识：主机名 + 进程号，便于排查 stale 任务。"""
    return f"{socket.gethostname()}:{os.getpid()}"


def create_job(db: Session, document_id: int) -> IngestionJob:
    job = IngestionJob(document_id=document_id, status="pending", attempts=0)
    db.add(job)
    db.commit()
    db.refresh(job)
    return job


def get_job(db: Session, job_id: int) -> IngestionJob | None:
    return db.get(IngestionJob, job_id)


def get_latest_job_for_document(db: Session, document_id: int) -> IngestionJob | None:
    stmt = (
        select(IngestionJob)
        .where(IngestionJob.document_id == document_id)
        .order_by(IngestionJob.id.desc())
        .limit(1)
    )
    return db.execute(stmt).scalar_one_or_none()


def claim_next_job(db: Session, worker_id: str) -> IngestionJob | None:
    """原子领取一条 pending 任务；没有任务返回 None。"""
    stmt = (
        select(IngestionJob)
        .where(IngestionJob.status == "pending")
        .order_by(IngestionJob.id)
        .with_for_update(skip_locked=True)
        .limit(1)
    )
    job = db.execute(stmt).scalar_one_or_none()
    if job is None:
        return None

    job.status = "running"
    job.worker_id = worker_id
    job.attempts += 1
    job.started_at = datetime.now(UTC)
    db.commit()
    db.refresh(job)
    return job


def mark_succeeded(db: Session, job_id: int) -> IngestionJob | None:
    job = db.get(IngestionJob, job_id)
    if job is None:
        return None
    job.status = "succeeded"
    job.finished_at = datetime.now(UTC)
    job.error = None
    db.commit()
    return job


def mark_failed(
    db: Session, job_id: int, error: str, *, retryable: bool = True
) -> IngestionJob | None:
    """失败后按 attempts 决定重试还是终态失败。

    retryable=False 用于空文档/格式错这类"重试也不会成功"的失败，直接进终态。
    """
    job = db.get(IngestionJob, job_id)
    if job is None:
        return None

    job.error = (error or "")[:2000]
    if retryable and job.attempts < job.max_attempts:
        # 退回队列，下次 claim 再尝试
        job.status = "pending"
        job.started_at = None
        job.worker_id = None
    else:
        job.status = "failed"
        job.finished_at = datetime.now(UTC)
        job.worker_id = None
    db.commit()
    return job


def reclaim_stale(db: Session, timeout_seconds: int = 1800) -> int:
    """回收长时间停留在 running 的任务；返回回收条数。

    - attempts 已达上限 -> failed
    - 否则 -> pending，等待重新 claim
    """
    now = datetime.now(UTC)
    cutoff = now - timedelta(seconds=timeout_seconds)
    base = (
        IngestionJob.status == "running",
        IngestionJob.started_at.is_not(None),
        IngestionJob.started_at < cutoff,
    )

    failed = db.execute(
        update(IngestionJob)
        .where(*base, IngestionJob.attempts >= IngestionJob.max_attempts)
        .values(status="failed", finished_at=now, error=STALE_ERROR, worker_id=None)
    )
    retried = db.execute(
        update(IngestionJob)
        .where(*base, IngestionJob.attempts < IngestionJob.max_attempts)
        .values(status="pending", started_at=None, error=STALE_ERROR, worker_id=None)
    )
    db.commit()
    return int(getattr(failed, "rowcount", 0) or 0) + int(getattr(retried, "rowcount", 0) or 0)