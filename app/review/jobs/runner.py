"""审查 job 执行与进程内 worker。

run_job：领取后的单条任务，负责续跑判断、节点进度、心跳、报告落盘和终态。
worker_loop：常驻循环，多个 task 用 SKIP LOCKED 并发领取（v1 固定 2 个）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import time
from pathlib import Path
from typing import Any, Callable

from app.database import SessionLocal
from app.models import ReviewJob
from app.review.jobs import queue as jobs
from app.review.agents.analyst import default_model
from app.review.workflow.context import ReviewContext
from app.review.jobs.events import review_events
from app.review.diff.extractor import extract_change_facts
from app.review.diff.git_diff import GitDiffError
from app.review.workflow.graph import build_review_graph

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
REVIEW_OUT_ROOT = PROJECT_ROOT / "data" / "reviews"

MAX_CONCURRENCY = 2
POLL_INTERVAL = 2.0
RECLAIM_INTERVAL = 60.0

Emit = Callable[[dict[str, Any]], None]


def _noop_emit(_: dict[str, Any]) -> None:
    pass


def worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


def _claim(wid: str) -> ReviewJob | None:
    with SessionLocal() as db:
        return jobs.claim_next_job(db, wid)


def _touch(job_id: str) -> None:
    with SessionLocal() as db:
        jobs.heartbeat(db, job_id)


def _progress_event(node: str, update: dict[str, Any]) -> dict[str, Any]:
    """把节点增量压成前端需要的最小字段，不转发报告正文。"""
    data: dict[str, Any] = {}
    if node == "scope":
        data["checks"] = update.get("checks_to_run") or []
    elif node == "diff_analyst":
        data["status"] = (update.get("change_summary") or {}).get("status")
    elif node == "doc_researcher":
        data["status"] = update.get("doc_status")
        data["findings"] = len(update.get("doc_findings") or [])
        data["missing"] = len(update.get("doc_missing") or [])
    elif node == "deterministic_checks":
        data["results"] = {
            c["kind"]: c["status"] for c in (update.get("checks") or [])
        }
    return {"type": "progress", "node": node, "status": "done", "data": data}


async def run_job(
    job: ReviewJob,
    *,
    checkpointer,
    model=None,
    emit: Emit = _noop_emit,
) -> None:
    """执行一条已领取的 job；异常在这里收敛成 job 状态。"""
    config = {"configurable": {"thread_id": job.checkpoint_thread_id}}

    try:
        graph = build_review_graph(model or default_model(), checkpointer=checkpointer)
        state = await graph.aget_state(config)

        # 图已完成（例如上次在写报告前崩溃）：不重跑，直接收尾。
        if state.values and not state.next:
            values = state.values
        else:
            if state.values and state.next:
                payload = None
            else:
                facts = await asyncio.to_thread(
                    extract_change_facts, Path(job.repo_path), job.base, job.head
                )
                payload = {
                    "repo_path": job.repo_path,
                    "base": facts.base,
                    "head": facts.head,
                    "change_facts": facts.to_dict(),
                }

            async for update in graph.astream(
                payload,
                config,
                context=ReviewContext(user_id=job.user_id),
                stream_mode="updates",
            ):
                for node in update:
                    _touch(job.job_id)
                    emit(_progress_event(node, update[node]))

            state = await graph.aget_state(config)
            values = state.values

        report_md = values.get("report_md")
        if not report_md:
            raise RuntimeError("图已结束但没有生成报告")

        report_dir = REVIEW_OUT_ROOT / job.job_id
        report_dir.mkdir(parents=True, exist_ok=True)
        (report_dir / "report.md").write_text(report_md, encoding="utf-8")
        (report_dir / "report.json").write_text(
            json.dumps(values.get("report_json") or {}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        (report_dir / "change_facts.json").write_text(
            json.dumps(values.get("change_facts") or {}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        with SessionLocal() as db:
            jobs.mark_succeeded(db, job.job_id, str(report_dir))
        emit({
            "type": "report",
            "status": "done",
            "data": {"job_id": job.job_id, "report_dir": str(report_dir)},
        })
    except Exception as exc:
        logger.exception("审查 job %s 失败", job.job_id)
        with SessionLocal() as db:
            jobs.mark_failed(
                db,
                job.job_id,
                str(exc),
                retryable=not isinstance(exc, GitDiffError),
            )
        emit({"type": "error", "job_id": job.job_id, "detail": str(exc)})


async def worker_loop(
    *,
    stop: asyncio.Event,
    checkpointer,
    model=None,
    poll_interval: float = POLL_INTERVAL,
) -> None:
    wid = worker_id()
    last_reclaim = 0.0

    while not stop.is_set():
        now = time.monotonic()
        if now - last_reclaim >= RECLAIM_INTERVAL:
            with SessionLocal() as db:
                jobs.reclaim_stale(db)
            last_reclaim = now

        job = await asyncio.to_thread(_claim, wid)
        if job is None:
            try:
                await asyncio.wait_for(stop.wait(), poll_interval)
            except TimeoutError:
                pass
            continue

        await run_job(
            job,
            checkpointer=checkpointer,
            model=model,
            emit=lambda event: review_events.publish(job.job_id, event),
        )


def start_review_workers(
    *,
    checkpointer,
    model=None,
    count: int = MAX_CONCURRENCY,
) -> tuple[asyncio.Event, list[asyncio.Task]]:
    """lifespan 启动用：创建固定数量的进程内 worker task。"""
    stop = asyncio.Event()
    tasks = [
        asyncio.create_task(
            worker_loop(stop=stop, checkpointer=checkpointer, model=model),
            name=f"review-worker-{i}",
        )
        for i in range(count)
    ]
    return stop, tasks


async def stop_review_workers(
    stop: asyncio.Event, tasks: list[asyncio.Task], timeout: float = 5.0
) -> None:
    stop.set()
    done, pending = await asyncio.wait(tasks, timeout=timeout)
    for task in pending:
        task.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)