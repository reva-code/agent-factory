"""Step execution: run one agent for one plan step with retries, messaging and bookkeeping."""

from collections.abc import Callable

from app import db
from app.db import utcnow
from app.llm.gateway import LLMError, Usage
from app.models import TaskStep
from app.runtime.agent_runtime import AgentResult, ExtraTool, StepContext, run_agent
from app.runtime.bus import SUPER_AGENT
from app.runtime.context import TaskRun
from app.runtime.guardrails import GuardrailExceeded
from app.services import agents as agent_svc


async def create_step_row(run: TaskRun, step_id: str, agent_id: str, agent_version: int, instruction: str,
                          depends_on: list[str] | None = None, parent_step_id: str | None = None,
                          depth: int = 0) -> int:  # fmt: skip
    async with db.SessionLocal() as s:
        row = TaskStep(
            task_id=run.task_id, step_id=step_id, agent_id=agent_id, agent_version=agent_version,
            instruction=instruction, depends_on=depends_on or [], parent_step_id=parent_step_id, depth=depth,
        )  # fmt: skip
        s.add(row)
        await s.commit()
        return row.id


async def execute_step(
    run: TaskRun,
    *,
    step_row_id: int,
    step_id: str,
    agent_id: str,
    agent_version: int | None,
    instruction: str,
    context: str = "",
    depth: int = 0,
    chain: list[str] | None = None,
    requester: str = SUPER_AGENT,
    tools_factory: Callable[[StepContext], dict[str, ExtraTool]] | None = None,
    collaboration_note: str = "",
    message_type: str | None = None,
    max_iterations: int | None = None,
) -> AgentResult:
    async with db.SessionLocal() as s:
        agent = await agent_svc.resolve(s, agent_id, agent_version)
    chain = (chain or []) + [agent_id]
    await run.update_step(step_row_id, status="running", started_at=utcnow())
    await run.emit("step_status", step_id=step_id, agent_id=agent_id, status="running", depth=depth)
    req = await run.send(requester, agent_id, message_type or "request", instruction, step_id=step_id, depth=depth)

    on_ax = (agent.version.runtime or "local") == "ax"
    # A sandbox run is expensive and may already have pushed work, so AX steps are not retried automatically.
    attempts = 1 if on_ax else 1 + run.settings.max_retries
    result = AgentResult(output="", success=False, usage=Usage(), error="not run")
    for attempt in range(attempts):
        ctx = StepContext(step_id=step_id, step_row_id=step_row_id, depth=depth, chain=chain, context=context,
                          collaboration_note=collaboration_note)  # fmt: skip
        if max_iterations:
            ctx.max_iterations = max_iterations
        if tools_factory:
            ctx.extra_tools = tools_factory(ctx)
        try:
            if on_ax:
                from app.ax.runner import run_ax_agent

                result = await run_ax_agent(run, agent, instruction, ctx)
            elif _in_actor(run, agent):
                from app.ax.actors import run_actor_agent

                result = await run_actor_agent(run, agent, instruction, ctx)
            else:
                result = await run_agent(run, agent, instruction, ctx)
        except GuardrailExceeded as e:
            result = AgentResult(output="", success=False, usage=Usage(), error=f"guardrail[{e.kind}]: {e}")
            await _finish_step(run, step_row_id, step_id, agent_id, req.id, requester, result, depth)
            raise
        except LLMError as e:
            result = AgentResult(output="", success=False, usage=Usage(), error=str(e))
        if result.success:
            break
        if attempt < attempts - 1:
            await run.emit("step_retry", step_id=step_id, agent_id=agent_id, attempt=attempt + 2, error=result.error)
            await run.send(SUPER_AGENT, agent_id, "info", f"Retrying step {step_id} after error: {result.error}", step_id=step_id)

    await _finish_step(run, step_row_id, step_id, agent_id, req.id, requester, result, depth)
    return result


def _in_actor(run: TaskRun, agent) -> bool:
    """AX mode: every agent runs in its own long-lived AX actor (the offline mock model stays in-process)."""
    s = run.settings
    model = agent.version.model or s.default_model
    return bool(s.ax.enabled and s.ax.run_all_agents and not model.startswith("mock/"))


async def _finish_step(run: TaskRun, step_row_id: int, step_id: str, agent_id: str, req_id: str, requester: str,
                       result: AgentResult, depth: int) -> None:  # fmt: skip
    status = "completed" if result.success else "failed"
    content = result.output if result.success else f"FAILED: {result.error}\n{result.output}".strip()
    await run.send(agent_id, requester, "response", content, reply_to=req_id, step_id=step_id, status=status, depth=depth)
    await run.update_step(step_row_id, status=status, output=result.output, error=result.error, finished_at=utcnow())
    await run.emit("step_status", step_id=step_id, agent_id=agent_id, status=status, depth=depth,
                   output=result.output[:4000], error=result.error)  # fmt: skip
    async with db.SessionLocal() as s:
        await agent_svc.record_outcome(s, agent_id, result.success)
