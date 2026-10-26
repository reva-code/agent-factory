import asyncio
import logging
from collections.abc import Awaitable, Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.models import Agent, AgentVersion, Message, Task, TaskStep, new_id
from app.schemas import MessageOut, TaskOut, TaskStepOut, TaskSummary
from app.services.errors import NotFound

log = logging.getLogger(__name__)


class TaskManager:
    """Owns the asyncio tasks running orchestrations, so they can be cancelled and resumed after approval."""

    def __init__(self):
        self._running: dict[str, asyncio.Task] = {}
        self.approvals: dict[str, asyncio.Future] = {}

    def start(self, task_id: str, factory: Callable[[], Awaitable[None]]) -> None:
        t = asyncio.create_task(self._guard(task_id, factory))
        self._running[task_id] = t
        t.add_done_callback(lambda _: self._running.pop(task_id, None))

    async def _guard(self, task_id: str, factory):
        try:
            await factory()
        except asyncio.CancelledError:
            async with db.SessionLocal() as s:
                task = await s.get(Task, task_id)
                if task and task.status not in ("completed", "failed", "rejected", "blocked"):
                    task.status = "cancelled"
                    await s.commit()
            from app.runtime.events import hub

            await hub.emit(task_id, "task_status", {"status": "cancelled"})
            await hub.emit(task_id, "task_end", {"status": "cancelled"})
        except Exception:
            log.exception("task %s crashed", task_id)

    def is_running(self, task_id: str) -> bool:
        return task_id in self._running

    def cancel(self, task_id: str) -> bool:
        t = self._running.get(task_id)
        if t:
            t.cancel()
            return True
        return False

    async def wait_for_approval(self, task_id: str) -> tuple[bool, str]:
        fut = asyncio.get_running_loop().create_future()
        self.approvals[task_id] = fut
        try:
            return await fut
        finally:
            self.approvals.pop(task_id, None)

    def resolve_approval(self, task_id: str, approved: bool, comment: str = "") -> bool:
        fut = self.approvals.get(task_id)
        if fut and not fut.done():
            fut.set_result((approved, comment))
            return True
        return False

    async def shutdown(self) -> None:
        for t in list(self._running.values()):
            t.cancel()
        await asyncio.gather(*self._running.values(), return_exceptions=True)


manager = TaskManager()


async def create_task(session: AsyncSession, requirement: str, require_approval: bool, rerun_of: str | None = None,
                      options: dict | None = None) -> Task:  # fmt: skip
    task = Task(id=new_id("tsk"), requirement=requirement, require_approval=require_approval, status="pending",
                rerun_of=rerun_of, decisions=[], options=options or None)  # fmt: skip
    session.add(task)
    await session.commit()
    return task


async def _agent_ids(session: AsyncSession, task_ids: list[str]) -> dict[str, list[str]]:
    rows = await session.execute(select(TaskStep.task_id, TaskStep.agent_id).where(TaskStep.task_id.in_(task_ids)))
    out: dict[str, list[str]] = {}
    for tid, aid in rows:
        if aid not in out.setdefault(tid, []):
            out[tid].append(aid)
    return out


async def list_tasks(session: AsyncSession, status: str | None = None, q: str | None = None, limit: int = 100) -> list[TaskSummary]:
    stmt = select(Task).order_by(Task.created_at.desc()).limit(limit)
    if status:
        stmt = stmt.where(Task.status == status)
    if q:
        stmt = stmt.where(Task.requirement.ilike(f"%{q}%"))
    tasks = list(await session.scalars(stmt))
    agents = await _agent_ids(session, [t.id for t in tasks])
    return [TaskSummary.model_validate(t).model_copy(update={"agent_ids": agents.get(t.id, [])}) for t in tasks]


async def get_task_out(session: AsyncSession, task_id: str) -> TaskOut:
    task = await session.get(Task, task_id)
    if task is None:
        raise NotFound(f"task {task_id} not found")
    steps = list(await session.scalars(select(TaskStep).where(TaskStep.task_id == task_id).order_by(TaskStep.id)))
    msgs = list(await session.scalars(select(Message).where(Message.task_id == task_id).order_by(Message.seq)))
    agent_ids = {s.agent_id for s in steps} | {d.get("agent_id") for d in task.decisions or [] if d.get("agent_id")}
    agents = {}
    for aid in agent_ids:
        head = await session.get(Agent, aid)
        if head:
            av = await session.get(AgentVersion, (aid, head.latest_version))
            agents[aid] = {"name": av.name if av else aid, "created_by": head.created_by,
                           "version": head.latest_version, "deleted": head.deleted}  # fmt: skip
    base = TaskSummary.model_validate(task).model_dump()
    base["agent_ids"] = list(dict.fromkeys(s.agent_id for s in steps))
    return TaskOut(
        **base,
        require_approval=task.require_approval,
        options=task.options,
        approval=task.approval,
        analysis=task.analysis,
        plan=task.plan,
        decisions=task.decisions or [],
        output=task.output,
        error=task.error,
        steps=[TaskStepOut.model_validate(s) for s in steps],
        messages=[MessageOut.model_validate(m) for m in msgs],
        agents=agents,
    )
