import asyncio
import json
import mimetypes

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sse_starlette.sse import EventSourceResponse

from app import db
from app.config import config
from app.db import get_session
from app.models import Task, TaskEvent
from app.runtime.events import TERMINAL_STATUSES, hub
from app.schemas import ApprovalIn, TaskIn, TaskOut, TaskSummary
from app.services import agents as agent_svc
from app.services import tasks as svc
from app.services.settings import get_settings

router = APIRouter(prefix="/api", tags=["tasks"])


@router.get("/tasks", response_model=list[TaskSummary])
async def list_tasks(status: str | None = None, q: str | None = None, limit: int = 100,
                     session: AsyncSession = Depends(get_session)):  # fmt: skip
    return await svc.list_tasks(session, status, q, limit)


@router.post("/tasks", response_model=TaskSummary, status_code=202)
async def create_task(body: TaskIn, session: AsyncSession = Depends(get_session)):
    """Hand a requirement to the Super Agent. Follow progress via GET /api/tasks/{id}/stream."""
    from app.orchestrator.super_agent import run_super_agent

    settings = await get_settings(session)
    approval = settings.require_approval_default if body.require_approval is None else body.require_approval
    options = {"ax_push": body.ax_push} if body.ax_push is not None else None
    task = await svc.create_task(session, body.requirement, require_approval=approval, options=options)
    svc.manager.start(task.id, lambda: run_super_agent(task.id))
    return TaskSummary.model_validate(task)


@router.post("/tasks/{task_id}/rerun", response_model=TaskSummary, status_code=202)
async def rerun_task(task_id: str, session: AsyncSession = Depends(get_session)):
    from app.orchestrator.super_agent import run_super_agent

    old = await session.get(Task, task_id)
    if old is None:
        raise HTTPException(404, "task not found")
    task = await svc.create_task(session, old.requirement, old.require_approval, rerun_of=task_id, options=old.options)
    svc.manager.start(task.id, lambda: run_super_agent(task.id))
    return TaskSummary.model_validate(task)


@router.post("/tasks/{task_id}/approve")
async def approve_task(task_id: str, body: ApprovalIn | None = None):
    if not svc.manager.resolve_approval(task_id, True, body.comment if body else ""):
        raise HTTPException(409, "task is not awaiting approval")
    return {"ok": True}


@router.post("/tasks/{task_id}/reject")
async def reject_task(task_id: str, body: ApprovalIn | None = None):
    if not svc.manager.resolve_approval(task_id, False, body.comment if body else ""):
        raise HTTPException(409, "task is not awaiting approval")
    return {"ok": True}


@router.get("/tasks/{task_id}", response_model=TaskOut)
async def get_task(task_id: str, session: AsyncSession = Depends(get_session)):
    return await svc.get_task_out(session, task_id)


@router.post("/tasks/{task_id}/cancel")
async def cancel_task(task_id: str):
    if not svc.manager.cancel(task_id):
        raise HTTPException(409, "task is not running")
    return {"ok": True}


@router.post("/agents/{agent_id}/run", response_model=TaskSummary, status_code=202)
async def run_agent_directly(agent_id: str, body: TaskIn, session: AsyncSession = Depends(get_session)):
    """Run one specific agent on an input, bypassing the Super Agent."""
    from app.orchestrator.direct import run_direct

    await agent_svc.get_head(session, agent_id)
    options = {"ax_push": body.ax_push} if body.ax_push is not None else None
    task = await svc.create_task(session, body.requirement, require_approval=False, options=options)
    svc.manager.start(task.id, lambda: run_direct(task.id, agent_id))
    return TaskSummary.model_validate(task)


@router.get("/tasks/{task_id}/trace")
async def task_trace(task_id: str):
    """Where this task's Langfuse trace is (when tracing is configured)."""
    from app.observability.langfuse_tracer import tracer

    return {"enabled": tracer.enabled, "url": tracer.trace_url(task_id)}


@router.get("/tasks/{task_id}/events")
async def task_events(task_id: str, after: int = 0, session: AsyncSession = Depends(get_session)):
    rows = await session.scalars(select(TaskEvent).where(TaskEvent.task_id == task_id, TaskEvent.id > after).order_by(TaskEvent.id))
    return [_payload(e) for e in rows]


def _payload(e: TaskEvent) -> dict:
    return {"id": e.id, "task_id": e.task_id, "type": e.type, "data": e.data, "timestamp": e.timestamp.isoformat()}


@router.get("/tasks/{task_id}/stream")
async def stream(task_id: str, request: Request, after: int = 0):
    """SSE: replays persisted events after `after` (or Last-Event-ID on reconnect), then streams live ones until the task ends."""
    last_id = request.headers.get("last-event-id")
    if last_id and last_id.isdigit():
        after = max(after, int(last_id))
    async with db.SessionLocal() as s:
        if await s.get(Task, task_id) is None:
            raise HTTPException(404, "task not found")
    q = hub.subscribe(task_id)  # subscribe before replay so nothing is missed in between

    async def gen():
        last = after
        try:
            async with db.SessionLocal() as s:
                rows = list(await s.scalars(select(TaskEvent).where(TaskEvent.task_id == task_id, TaskEvent.id > after)
                                            .order_by(TaskEvent.id)))  # fmt: skip
                task = await s.get(Task, task_id)
            ended = False
            for e in rows:
                last = e.id
                ended = ended or e.type == "task_end"
                yield {"id": str(e.id), "data": json.dumps(_payload(e))}
            if ended or (task.status in TERMINAL_STATUSES and not svc.manager.is_running(task_id)):
                return
            while True:
                if await request.is_disconnected():
                    return
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15)
                except TimeoutError:
                    yield {"event": "ping", "data": "{}"}
                    continue
                if ev["id"] <= last:
                    continue
                last = ev["id"]
                yield {"id": str(ev["id"]), "data": json.dumps(ev)}
                if ev["type"] == "task_end":
                    return
        finally:
            hub.unsubscribe(task_id, q)

    return EventSourceResponse(gen())


@router.get("/tasks/{task_id}/files")
async def list_files(task_id: str):
    root = config.workspace_dir / task_id
    if not root.exists():
        return []
    return [{"path": str(p.relative_to(root)), "size": p.stat().st_size}
            for p in sorted(root.rglob("*")) if p.is_file() and not p.name.startswith(".")]  # fmt: skip


@router.get("/tasks/{task_id}/files/{path:path}")
async def get_file(task_id: str, path: str):
    root = (config.workspace_dir / task_id).resolve()
    f = (root / path).resolve()
    if not f.is_relative_to(root) or not f.is_file():
        raise HTTPException(404, "file not found")
    return FileResponse(f, media_type=mimetypes.guess_type(f.name)[0] or "text/plain")


class ReviewIn(BaseModel):
    decision: str  # "push" | "nopush" | "reject"


@router.post("/tasks/{task_id}/steps/{step_id}/review")
async def review_step(task_id: str, step_id: str, body: ReviewIn):
    """Decide on an AX agent's change: commit and push it, commit without pushing, or reject it."""
    from app.ax.runner import decide

    if not decide(task_id, step_id, body.decision):
        raise HTTPException(409, "this step is not waiting for review (or the decision is not push/nopush/reject)")
    return {"ok": True}


@router.post("/tasks/{task_id}/steps/{step_id}/sandbox/{action}")
async def sandbox_action(task_id: str, step_id: str, action: str):
    """Pause, suspend or resume the AX sandbox running this step."""
    from app.ax.client import AXError
    from app.ax.runner import sandbox_action as act

    if action not in ("pause", "suspend", "resume"):
        raise HTTPException(422, "action must be pause, suspend or resume")
    try:
        await act(task_id, step_id, action)
    except AXError as e:
        raise HTTPException(409, str(e)) from e
    return {"ok": True}
