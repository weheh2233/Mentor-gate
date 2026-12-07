"""发布风险审查入口：建 job 并订阅 node 级 SSE 进度。"""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.database import get_db
from app.models import ReviewJob, User
from app.review.jobs import queue as jobs
from app.review.jobs.events import review_events
from app.review.diff.git_diff import GitDiffError, list_refs
from app.review.jobs.service import submit_job
from app.schemas.review import ReviewStreamRequest
from app.services.chat_stream_service import encode_event
from app.services.repo_config import RepoConfigError, resolve_user_repo

router = APIRouter(tags=["review"])

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
}


async def _stream_events(job_id: str, queue: asyncio.Queue):
    sequence = 1
    try:
        yield encode_event(
            {"type": "started", "job_id": job_id, "status": "pending"}, sequence
        )
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), 15)
            except TimeoutError:
                yield ": keepalive\n\n"
                continue

            sequence += 1
            yield encode_event(event, sequence)
            if event.get("type") in ("report", "error"):
                break
    finally:
        review_events.unsubscribe(job_id, queue)

    sequence += 1
    yield encode_event("[DONE]", sequence)


async def _job_stream_events(job_id: str, status: str, queue: asyncio.Queue):
    sequence = 1
    try:
        yield encode_event(
            {"type": "started", "job_id": job_id, "status": status}, sequence
        )
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), 15)
            except TimeoutError:
                yield ": keepalive\n\n"
                continue

            sequence += 1
            yield encode_event(event, sequence)
            if event.get("type") in ("report", "error"):
                break
    finally:
        review_events.unsubscribe(job_id, queue)

    sequence += 1
    yield encode_event("[DONE]", sequence)


async def _terminal_events(job: ReviewJob):
    sequence = 1
    yield encode_event(
        {"type": "started", "job_id": job.job_id, "status": job.status}, sequence
    )
    sequence += 1
    if job.status == "succeeded":
        yield encode_event(
            {
                "type": "report",
                "status": "done",
                "data": {"job_id": job.job_id, "report_dir": job.report_dir},
            },
            sequence,
        )
    else:
        yield encode_event(
            {
                "type": "error",
                "job_id": job.job_id,
                "detail": job.error or job.status,
            },
            sequence,
        )
    sequence += 1
    yield encode_event("[DONE]", sequence)


def _job_dict(job: ReviewJob) -> dict:
    return {
        "job_id": job.job_id,
        "status": job.status,
        "repo_path": job.repo_path,
        "base": job.base,
        "head": job.head,
        "attempts": job.attempts,
        "report_dir": job.report_dir,
        "error": job.error,
        "created_at": job.created_at,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
    }


@router.get("/release-review/refs")
def release_review_refs(
    limit: int = Query(20, ge=1, le=50),
    current: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        repo = resolve_user_repo(db, current.id)
    except RepoConfigError as exc:
        raise HTTPException(422, str(exc)) from None
    try:
        return list_refs(repo, limit=limit)
    except GitDiffError as exc:
        raise HTTPException(422, str(exc)) from None


@router.get("/release-review/jobs")
def list_review_jobs(
    limit: int = Query(20, ge=1, le=100),
    current: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return [_job_dict(job) for job in jobs.list_jobs(db, current.id, limit)]


@router.get("/release-review/jobs/{job_id}")
def get_review_job(
    job_id: str,
    current: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    job = jobs.get_job(db, job_id)
    if job is None or job.user_id != current.id:
        raise HTTPException(404, "审查任务不存在")
    return _job_dict(job)


@router.get("/release-review/jobs/{job_id}/stream")
async def stream_review_job(
    job_id: str,
    current: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    job = jobs.get_job(db, job_id)
    if job is None or job.user_id != current.id:
        raise HTTPException(404, "审查任务不存在")

    if job.status in ("succeeded", "failed", "cancelled"):
        return StreamingResponse(
            _terminal_events(job), media_type="text/event-stream", headers=SSE_HEADERS
        )

    queue = review_events.subscribe(job_id)
    db.refresh(job)
    if job.status in ("succeeded", "failed", "cancelled"):
        review_events.unsubscribe(job_id, queue)
        return StreamingResponse(
            _terminal_events(job), media_type="text/event-stream", headers=SSE_HEADERS
        )

    return StreamingResponse(
        _job_stream_events(job_id, job.status, queue),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


@router.get("/release-review/jobs/{job_id}/report")
def download_review_report(
    job_id: str,
    current: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    job = jobs.get_job(db, job_id)
    if job is None or job.user_id != current.id:
        raise HTTPException(404, "审查任务不存在")
    if job.status != "succeeded" or not job.report_dir:
        raise HTTPException(409, "报告尚未生成")
    path = Path(job.report_dir) / "report.md"
    if not path.is_file():
        raise HTTPException(404, "报告文件不存在")
    return FileResponse(path, media_type="text/markdown", filename=f"{job_id}.md")


@router.post("/release-review/stream")
async def release_review_stream(
    req: ReviewStreamRequest,
    current: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        job = submit_job(
            db,
            user_id=current.id,
            repo=req.repo,
            base=req.base,
            head=req.head,
            client_request_id=req.client_request_id,
        )
    except (RepoConfigError, GitDiffError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from None
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from None

    if job.status in ("succeeded", "failed", "cancelled"):
        return StreamingResponse(
            _terminal_events(job), media_type="text/event-stream", headers=SSE_HEADERS
        )

    queue = review_events.subscribe(job.job_id)
    return StreamingResponse(
        _stream_events(job.job_id, queue),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )