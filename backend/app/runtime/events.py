"""Task event log: every event is persisted (for replay) and fanned out to live SSE subscribers."""

import asyncio
from collections import defaultdict
from typing import Any

from app import db
from app.db import utcnow
from app.models import TaskEvent

TERMINAL_STATUSES = {"completed", "failed", "rejected", "cancelled", "blocked"}


class EventHub:
    def __init__(self):
        self._subs: dict[str, set[asyncio.Queue]] = defaultdict(set)

    def subscribe(self, task_id: str) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=10_000)
        self._subs[task_id].add(q)
        return q

    def unsubscribe(self, task_id: str, q: asyncio.Queue) -> None:
        self._subs[task_id].discard(q)
        if not self._subs[task_id]:
            self._subs.pop(task_id, None)

    async def emit(self, task_id: str, type: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
        data = data or {}
        async with db.SessionLocal() as s:
            ev = TaskEvent(task_id=task_id, type=type, data=data, timestamp=utcnow())
            s.add(ev)
            await s.commit()
            payload = {"id": ev.id, "task_id": task_id, "type": type, "data": data, "timestamp": ev.timestamp.isoformat()}
        from app.observability.langfuse_tracer import tracer

        tracer.on_event(task_id, type, data)
        for q in list(self._subs.get(task_id, ())):
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                pass  # slow consumer; it can resync via ?after=<id>
        return payload


hub = EventHub()
