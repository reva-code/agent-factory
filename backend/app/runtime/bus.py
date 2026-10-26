"""Agent-to-agent message bus.

`MessageBus` is the abstraction; `InProcessBus` is an asyncio implementation. A Redis implementation would
publish to a channel per task and use BLPOP / pub-sub for replies; nothing else in the code base needs to change.
"""

import asyncio
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Literal

from app import db
from app.db import utcnow
from app.models import Message
from app.runtime.events import hub

MessageType = Literal["request", "response", "info", "handoff"]

SUPER_AGENT = "super_agent"
USER = "user"


@dataclass
class BusMessage:
    task_id: str
    from_agent: str
    to_agent: str | None  # None = broadcast
    type: MessageType
    content: str
    meta: dict[str, Any] = field(default_factory=dict)
    id: str = field(default_factory=lambda: f"msg_{uuid.uuid4().hex[:12]}")
    reply_to: str | None = None


class MessageBus(ABC):
    @abstractmethod
    async def send(self, msg: BusMessage) -> BusMessage: ...

    @abstractmethod
    def subscribe(self, task_id: str, agent_id: str | None = None) -> asyncio.Queue: ...

    @abstractmethod
    async def wait_reply(self, msg_id: str, timeout: float) -> BusMessage: ...


class InProcessBus(MessageBus):
    def __init__(self):
        self._seq: dict[str, int] = {}
        self._seq_lock = asyncio.Lock()
        self._pending: dict[str, asyncio.Future] = {}
        self._subs: dict[tuple[str, str | None], set[asyncio.Queue]] = {}

    async def _next_seq(self, task_id: str) -> int:
        async with self._seq_lock:
            if task_id not in self._seq:
                from sqlalchemy import func, select

                async with db.SessionLocal() as s:
                    self._seq[task_id] = (await s.scalar(select(func.max(Message.seq)).where(Message.task_id == task_id))) or 0
            self._seq[task_id] += 1
            return self._seq[task_id]

    async def send(self, msg: BusMessage) -> BusMessage:
        seq = await self._next_seq(msg.task_id)
        meta = {**msg.meta, **({"reply_to": msg.reply_to} if msg.reply_to else {})}
        async with db.SessionLocal() as s:
            row = Message(
                id=msg.id, seq=seq, task_id=msg.task_id, from_agent=msg.from_agent, to_agent=msg.to_agent,
                type=msg.type, content=msg.content, meta=meta, timestamp=utcnow(),
            )  # fmt: skip
            s.add(row)
            await s.commit()
            ts = row.timestamp.isoformat()
        await hub.emit(
            msg.task_id,
            "message",
            {"id": msg.id, "seq": seq, "from_agent": msg.from_agent, "to_agent": msg.to_agent, "type": msg.type,
             "content": msg.content, "meta": meta, "timestamp": ts},
        )  # fmt: skip
        if msg.reply_to and msg.reply_to in self._pending:
            fut = self._pending.pop(msg.reply_to)
            if not fut.done():
                fut.set_result(msg)
        for key in ((msg.task_id, None), (msg.task_id, msg.to_agent)):
            for q in list(self._subs.get(key, ())):
                q.put_nowait(msg)
        return msg

    def subscribe(self, task_id: str, agent_id: str | None = None) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self._subs.setdefault((task_id, agent_id), set()).add(q)
        return q

    def expect_reply(self, msg_id: str) -> None:
        self._pending.setdefault(msg_id, asyncio.get_running_loop().create_future())

    async def wait_reply(self, msg_id: str, timeout: float) -> BusMessage:
        self.expect_reply(msg_id)
        try:
            return await asyncio.wait_for(self._pending[msg_id], timeout)
        finally:
            self._pending.pop(msg_id, None)


_bus: MessageBus = InProcessBus()


def get_bus() -> MessageBus:
    return _bus
