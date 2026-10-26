"""TaskRun: shared state for one executing task (budget, workspace, bus, persistence helpers)."""

import asyncio
from typing import Any

from app import db
from app.config import config
from app.db import utcnow
from app.llm.gateway import LLMGateway, Usage, get_gateway
from app.models import Task, TaskStep
from app.runtime.bus import BusMessage, MessageBus, get_bus
from app.observability.langfuse_tracer import current_task_id
from app.runtime.events import hub
from app.runtime.guardrails import Budget
from app.schemas import RuntimeSettings


class TaskRun:
    def __init__(self, task_id: str, settings: RuntimeSettings, bus: MessageBus | None = None,
                 gateway: LLMGateway | None = None):  # fmt: skip
        self.task_id = task_id
        current_task_id.set(task_id)  # model calls made for this task join its Langfuse trace
        self.settings = settings
        self.budget = Budget.from_settings(settings)
        self.bus = bus or get_bus()
        self.gateway = gateway or get_gateway()
        if gateway is None and settings.ax.enabled and settings.ax.run_all_agents:
            from app.ax.actors import AXGateway  # AX mode: the Super Agent thinks in its own AX actor

            self.gateway = AXGateway(self, self.gateway)
        self.workspace = config.workspace_dir / task_id
        self.workspace.mkdir(parents=True, exist_ok=True)
        self._lock = asyncio.Lock()
        self.semaphore = asyncio.Semaphore(settings.max_parallel)

    async def emit(self, type: str, **data: Any) -> dict[str, Any]:
        return await hub.emit(self.task_id, type, data)

    async def update_task(self, **fields: Any) -> None:
        async with db.SessionLocal() as s:
            task = await s.get(Task, self.task_id)
            for k, v in fields.items():
                setattr(task, k, v)
            await s.commit()

    async def set_status(self, status: str, **fields: Any) -> None:
        await self.update_task(status=status, **fields)
        await self.emit("task_status", status=status)

    async def charge(self, usage: Usage, step_row_id: int | None = None) -> None:
        async with self._lock:
            self.budget.charge(usage)
            total = self.budget.usage
            async with db.SessionLocal() as s:
                task = await s.get(Task, self.task_id)
                task.tokens_in, task.tokens_out, task.cost_usd = total.tokens_in, total.tokens_out, total.cost_usd
                if step_row_id is not None:
                    step = await s.get(TaskStep, step_row_id)
                    step.tokens_in += usage.tokens_in
                    step.tokens_out += usage.tokens_out
                    step.cost_usd += usage.cost_usd
                await s.commit()
        await self.emit(
            "usage", tokens_in=total.tokens_in, tokens_out=total.tokens_out, cost_usd=round(total.cost_usd, 6),
            turns=self.budget.turns,
        )  # fmt: skip

    async def send(self, from_agent: str, to_agent: str | None, type: str, content: str,
                   reply_to: str | None = None, **meta: Any) -> BusMessage:  # fmt: skip
        return await self.bus.send(
            BusMessage(task_id=self.task_id, from_agent=from_agent, to_agent=to_agent, type=type,  # type: ignore[arg-type]
                       content=content, meta=meta, reply_to=reply_to)
        )  # fmt: skip

    async def update_step(self, step_row_id: int, **fields: Any) -> None:
        async with db.SessionLocal() as s:
            step = await s.get(TaskStep, step_row_id)
            for k, v in fields.items():
                setattr(step, k, v)
            await s.commit()

    async def finish(self, status: str, output: str | None = None, error: str | None = None) -> None:
        await self.update_task(status=status, output=output, error=error, finished_at=utcnow(), approval=None)
        await self.emit("task_status", status=status)
        await self.emit("task_end", status=status, output=output, error=error)
