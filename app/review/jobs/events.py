"""审查进度的事件总线。

worker 发布，SSE 路由订阅；订阅者断开只移除队列，不影响 job。
v1 不做历史事件重放，重连只查 job 状态。
"""

from __future__ import annotations

import asyncio
from typing import Any


class ReviewEventBus:
    def __init__(self) -> None:
        self._subscribers: dict[str, set[asyncio.Queue]] = {}

    def subscribe(self, job_id: str) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue()
        self._subscribers.setdefault(job_id, set()).add(queue)
        return queue

    def unsubscribe(self, job_id: str, queue: asyncio.Queue) -> None:
        queues = self._subscribers.get(job_id)
        if not queues:
            return
        queues.discard(queue)
        if not queues:
            self._subscribers.pop(job_id, None)

    def publish(self, job_id: str, event: dict[str, Any]) -> None:
        for queue in self._subscribers.get(job_id, ()):
            queue.put_nowait(event)


review_events = ReviewEventBus()