"""The Super Agent: analyze -> match (reuse or create) -> plan -> [approve] -> execute -> synthesize."""

import asyncio
import logging
import time
from typing import Any

from app import db
from app.db import utcnow
from app.guards.runner import blocked_message, enforce
from app.llm.gateway import LLMError
from app.models import Task
from app.orchestrator import prompts
from app.orchestrator.matcher import Decision, create_designed_agent, match_subtask
from app.orchestrator.plan_runner import run_plan, strategy_of, topo_order
from app.orchestrator.schemas import AgentDesign, Analysis, OntoAnalysis, Subtask
from app.runtime.agent_runtime import AgentResult
from app.runtime.bus import SUPER_AGENT, USER
from app.runtime.context import TaskRun
from app.runtime.guardrails import GuardrailExceeded
from app.services.settings import get_settings
from app.services.tasks import manager
from app.skills.builtin import ToolContext, list_files

log = logging.getLogger(__name__)


async def run_super_agent(task_id: str) -> None:
    async with db.SessionLocal() as s:
        settings = await get_settings(s)
        task = await s.get(Task, task_id)
        requirement, require_approval = task.requirement, task.require_approval
    run = TaskRun(task_id, settings)
    try:
        await _pipeline(run, requirement, require_approval)
    except GuardrailExceeded as e:
        await _fail(run, f"guardrail[{e.kind}]: {e}")
    except LLMError as e:
        await _fail(run, f"LLM error: {e}")
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.exception("super agent crashed on %s", task_id)
        await _fail(run, f"{type(e).__name__}: {e}")


async def _fail(run: TaskRun, error: str) -> None:
    await run.send(SUPER_AGENT, USER, "info", f"Task failed: {error}", kind="error")
    await run.finish("failed", error=error)


async def _pipeline(run: TaskRun, requirement: str, require_approval: bool) -> None:
    await run.set_status("analyzing", started_at=utcnow())
    await run.send(USER, SUPER_AGENT, "request", requirement)

    # 0. Input guards
    if blocked := await enforce(run, requirement, "input"):
        await run.finish("blocked", error=blocked_message(blocked, "input"))
        return

    # 1. Analyze
    analysis = await analyze(run, requirement)
    await run.update_task(analysis=analysis.model_dump())
    await run.emit("analysis", analysis=analysis.model_dump())
    await run.send(SUPER_AGENT, None, "info",
                   f"Analysis: {analysis.summary}\nMode: {analysis.mode} · {len(analysis.subtasks)} subtask(s). "
                   f"{analysis.reasoning}", kind="analysis")  # fmt: skip

    # 2. Match: reuse or create, per subtask
    await run.set_status("matching")
    reserved: dict[str, AgentDesign] = {}
    decisions: list[Decision] = []
    for sub in analysis.subtasks:
        d = await match_subtask(run, sub, reserved)
        decisions.append(d)
        await run.update_task(decisions=[x.to_dict() for x in decisions])
        await run.emit("decision", decision=d.to_dict())
        await run.send(SUPER_AGENT, None, "info", d.reasoning, kind="decision", subtask_id=sub.id,
                       agent_id=d.agent_id, action=d.action, score=d.score)  # fmt: skip

    # 3. Plan
    plan = build_plan(analysis, decisions, run.settings.max_depth)
    await run.update_task(plan=plan)
    await run.emit("plan", plan=plan)

    # 4. Human in the loop
    if require_approval:
        approved, comment = await request_approval(run, plan, reserved)
        if not approved:
            await run.send(USER, SUPER_AGENT, "info", f"Plan rejected. {comment}".strip(), kind="rejected")
            await run.finish("rejected", error=comment or "Plan rejected by user")
            return
        run.budget.deadline = time.monotonic() + run.settings.task_timeout_s  # waiting doesn't count

    # 5. Create the new agents (saved to the repository for future reuse)
    for agent_id, design in reserved.items():
        agent = await create_designed_agent(agent_id, design.model_dump(), run.task_id)
        await run.emit("agent_created", agent=agent.model_dump(mode="json"))
        await run.send(SUPER_AGENT, None, "info", f"Created and saved new agent “{agent.name}” "
                       f"(skills: {', '.join(k.skill_id for k in agent.skills) or 'none'}).",
                       kind="agent_created", agent_id=agent.id)  # fmt: skip

    # 6. Execute
    await run.set_status("running")
    from app.orchestrator.collaboration import collaboration_for  # phase 4: agent-to-agent tools

    tools_factory, note = await collaboration_for(run, plan)
    results = await run_plan(run, plan["steps"], tools_factory=tools_factory, collaboration_note=note)

    # 7. Synthesize
    output, ok = await synthesize(run, requirement, plan, results)

    # 8. Output guards (the answer is withheld if blocked)
    if output and (blocked := await enforce(run, output, "output")):
        await run.finish("blocked", error=blocked_message(blocked, "output"))
        return
    await run.send(SUPER_AGENT, USER, "response", output, kind="final")
    failed = [sid for sid, r in results.items() if r is None or not r.success]
    await run.finish("completed" if ok else "failed", output=output,
                     error=f"steps failed or skipped: {', '.join(failed)}" if failed else None)  # fmt: skip


async def analyze(run: TaskRun, requirement: str) -> Analysis:
    run.budget.take_turn()
    user = prompts.ANALYZE_USER.format(requirement=requirement)
    schema: type[Analysis] = Analysis
    if run.settings.match_strategy == "ontology":  # also tag each subtask with capability classes
        from app.ontology.reasoner import taxonomy_text

        user += prompts.ONTOLOGY_ANALYZE.format(taxonomy=taxonomy_text())
        schema = OntoAnalysis
    analysis, usage = await run.gateway.complete_json(
        model=run.settings.orchestrator_model,
        messages=[{"role": "system", "content": prompts.ANALYZE_SYSTEM}, {"role": "user", "content": user}],
        schema=schema,
        purpose="analyze",
        reasoning_effort=run.settings.reasoning_effort,
    )
    await run.charge(usage)
    if not analysis.subtasks:
        analysis.subtasks = [Subtask(id="t1", description=requirement, capabilities=analysis.capabilities)]
    seen: set[str] = set()
    for i, sub in enumerate(analysis.subtasks):
        if not sub.id or sub.id in seen:
            sub.id = f"t{i + 1}"
        seen.add(sub.id)
    analysis.mode = "single" if len(analysis.subtasks) == 1 else "multi"
    return analysis


def build_plan(analysis: Analysis, decisions: list[Decision], max_depth: int) -> dict[str, Any]:
    by_sub = {d.subtask_id: d for d in decisions}
    steps = topo_order([
        {"id": sub.id, "subtask_id": sub.id, "agent_id": by_sub[sub.id].agent_id, "agent_name": by_sub[sub.id].agent_name,
         "action": by_sub[sub.id].action, "instruction": sub.description, "depends_on": list(sub.depends_on)}
        for sub in analysis.subtasks
    ])  # fmt: skip
    strategy = strategy_of(steps)
    return {
        "strategy": strategy,
        "hierarchical": max_depth > 0 and len(steps) > 0,
        "steps": steps,
        "reasoning": analysis.reasoning,
    }


async def request_approval(run: TaskRun, plan: dict[str, Any], reserved: dict[str, AgentDesign]) -> tuple[bool, str]:
    payload = {"plan": plan, "new_agents": [{"agent_id": aid, **d.model_dump()} for aid, d in reserved.items()]}
    await run.update_task(status="awaiting_approval", approval={"kind": "plan", "payload": payload})
    await run.emit("task_status", status="awaiting_approval")
    await run.emit("approval_required", **payload)
    n_new = len(reserved)
    await run.send(SUPER_AGENT, USER, "request",
                   f"Please approve the plan ({len(plan['steps'])} step(s), {n_new} new agent(s) to create).",
                   kind="approval")  # fmt: skip
    approved, comment = await manager.wait_for_approval(run.task_id)
    await run.update_task(approval=None)
    await run.emit("approval_resolved", approved=approved, comment=comment)
    if approved:
        await run.send(USER, SUPER_AGENT, "response", f"Approved. {comment}".strip(), kind="approval")
    return approved, comment


async def synthesize(run: TaskRun, requirement: str, plan: dict[str, Any],
                     results: dict[str, AgentResult | None]) -> tuple[str, bool]:  # fmt: skip
    ok = all(r is not None and r.success for r in results.values())
    steps = plan["steps"]
    if len(steps) == 1:
        r = results[steps[0]["id"]]
        return (r.output if r and r.output else (r.error if r else "Step did not run.")) or "", ok

    await run.emit("synthesizing")

    def step_text(s: dict[str, Any]) -> str:
        r = results.get(s["id"])
        body = f"Output:\n{r.output}" if r and r.success else f"FAILED/SKIPPED: {(r.error if r else None) or 'dependency failed'}"
        return f"### Step {s['id']} — {s['agent_name']}\nInstruction: {s['instruction']}\n{body}"

    outputs = "\n\n".join(step_text(s) for s in steps)
    files = await list_files({}, ToolContext(run.task_id, SUPER_AGENT, run.workspace))
    run.budget.take_turn()
    resp = await run.gateway.complete(
        model=run.settings.orchestrator_model,
        messages=[{"role": "system", "content": prompts.SYNTHESIZE_SYSTEM},
                  {"role": "user", "content": prompts.SYNTHESIZE_USER.format(
                      requirement=requirement, outputs=outputs, files=files)}],  # fmt: skip
        purpose="synthesize",
        reasoning_effort=run.settings.reasoning_effort,
        mock_hint={"outputs": [results[s["id"]].output for s in steps if results.get(s["id"]) and results[s["id"]].success]},
    )  # fmt: skip
    await run.charge(resp.usage)
    return resp.content, ok
