"""Run a single, explicitly chosen agent on an input (no Super Agent). Used by POST /api/agents/{id}/run."""

from app import db
from app.db import utcnow
from app.guards.runner import blocked_message, enforce
from app.orchestrator.executor import create_step_row, execute_step
from app.runtime.bus import USER
from app.runtime.context import TaskRun
from app.runtime.guardrails import GuardrailExceeded
from app.services import agents as agent_svc
from app.services.settings import get_settings


async def run_direct(task_id: str, agent_id: str) -> None:
    async with db.SessionLocal() as s:
        settings = await get_settings(s)
        agent = await agent_svc.get_agent(s, agent_id)
        from app.models import Task

        requirement = (await s.get(Task, task_id)).requirement
    run = TaskRun(task_id, settings)
    await run.update_task(started_at=utcnow())
    if blocked := await enforce(run, requirement, "input"):
        await run.finish("blocked", error=blocked_message(blocked, "input"))
        return
    await run.set_status("running", started_at=utcnow(), plan={"mode": "single", "steps": [
        {"id": "s1", "agent_id": agent_id, "instruction": requirement, "depends_on": []}]})
    await run.emit("plan", plan={"mode": "single", "steps": [{"id": "s1", "agent_id": agent_id, "agent_name": agent.name,
                                                              "instruction": requirement, "depends_on": []}]})
    row = await create_step_row(run, "s1", agent_id, agent.version, requirement)
    try:
        result = await execute_step(run, step_row_id=row, step_id="s1", agent_id=agent_id, agent_version=agent.version,
                                    instruction=requirement, requester=USER)
    except GuardrailExceeded as e:
        await run.finish("failed", error=f"guardrail[{e.kind}]: {e}")
        return
    if result.success and result.output and (blocked := await enforce(run, result.output, "output")):
        await run.finish("blocked", error=blocked_message(blocked, "output"))
    elif result.success:
        await run.finish("completed", output=result.output)
    else:
        await run.finish("failed", output=result.output or None, error=result.error)
