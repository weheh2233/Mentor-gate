"""入库 worker：领取任务 → 调用 pipeline → 标记结果。

两种运行方式：
    python -m app.rag.worker                # 独立进程（推荐，演示/生产都稳）
    RAG_WORKER_ENABLED=true uvicorn ...     # lifespan 内后台线程（开发便利）

队列语义由 jobs.py 保证（FOR UPDATE SKIP LOCKED），同时跑多个 worker 不会抢同一条任务。
"""

from __future__ import annotations

import argparse
import logging
import threading
import time

from app.database import SessionLocal
from app.rag import jobs, storage
from app.rag.loader import UnsupportedFormatError
from app.rag.pipeline import EmptyDocumentError, process_document

logger = logging.getLogger(__name__)

# 这些错误重试也不会成功（文件没了、格式不支持、解析不出文字），直接进终态。
NON_RETRYABLE = (
    EmptyDocumentError,
    UnsupportedFormatError,
    storage.StorageError,
    FileNotFoundError,
)

# 每隔多久回收一次卡在 running 的任务（秒）
RECLAIM_INTERVAL = 60.0


def _process_job(job_id: int, document_id: int) -> None:
    """在一个独立 session 里处理单条任务，把异常收敛成 job 的成败状态。"""
    with SessionLocal() as db:
        try:
            process_document(db, document_id)
            jobs.mark_succeeded(db, job_id)
        except Exception as exc:
            logger.exception("文档 %s 入库失败", document_id)
            jobs.mark_failed(
                db,
                job_id,
                str(exc),
                retryable=not isinstance(exc, NON_RETRYABLE),
            )


def run_worker(
    stop_event: threading.Event | None = None, poll_interval: float = 2.0
) -> None:
    """常驻消费循环。stop_event 置位后退出（lifespan 关闭时用）。"""
    worker_id = jobs.new_worker_id()
    logger.info("RAG worker 启动：%s", worker_id)
    last_reclaim = 0.0

    while not (stop_event is not None and stop_event.is_set()):
        with SessionLocal() as db:
            now = time.monotonic()
            if now - last_reclaim >= RECLAIM_INTERVAL:
                # 启动时立即回收一次，之后定期回收；返回条数只用于调试。
                reclaimed = jobs.reclaim_stale(db)
                if reclaimed:
                    logger.warning("回收 stale 任务 %s 条", reclaimed)
                last_reclaim = now

            job = jobs.claim_next_job(db, worker_id)
            # session 即将关闭，先把要用的字段取出来。
            job_id = job.id if job else None
            document_id = job.document_id if job else None

        if job_id is None:
            if stop_event is not None:
                stop_event.wait(poll_interval)  # 可被立即唤醒的 sleep
            else:
                time.sleep(poll_interval)
            continue

        _process_job(job_id, document_id)#执行任务


def drain_once() -> int:
    """把当前队列处理干净后返回处理条数；测试/演示用，不常驻。"""
    worker_id = jobs.new_worker_id()
    processed = 0
    while True:
        with SessionLocal() as db:
            job = jobs.claim_next_job(db, worker_id)
            if job is None:
                return processed
            job_id = job.id
            document_id = job.document_id
        _process_job(job_id, document_id)
        processed += 1


def start_worker_thread(
    poll_interval: float = 2.0,
) -> tuple[threading.Event, threading.Thread]:
    """供 FastAPI lifespan 使用：后台 daemon 线程跑消费循环。"""
    stop = threading.Event()
    thread = threading.Thread(
        target=run_worker,
        args=(stop, poll_interval),
        name="rag-worker",
        daemon=True,
    )
    thread.start()
    return stop, thread


def stop_worker_thread(
    stop: threading.Event, thread: threading.Thread, timeout: float = 5.0
) -> None:
    """通知线程退出并等待收尾；worker 正在处理的任务等它跑完当前一轮。"""
    stop.set()
    thread.join(timeout)


def main() -> None:
    #「独立进程」这条使用路径准备的入口（比如你终端单独运行），另一条是FastAPI的lifespan控制的
    parser = argparse.ArgumentParser(description="RAG 入库 worker")
    parser.add_argument("--once", action="store_true", help="处理到队列为空后退出")
    parser.add_argument("--poll-interval", type=float, default=2.0)
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    if args.once:
        count = drain_once()
        logger.info("队列已清空，共处理 %s 条", count)
        return

    stop = threading.Event()
    try:
        run_worker(stop, args.poll_interval)
    except KeyboardInterrupt:
        stop.set()
        logger.info("收到 Ctrl+C，worker 退出")


if __name__ == "__main__":
    main()