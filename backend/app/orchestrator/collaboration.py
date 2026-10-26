"""Agent-to-agent collaboration tools injected into every agent of a Super Agent task.

- ask_agent:          ask another agent a question; runs it as a nested step and returns its answer
- delegate_to_agent:  hand off a subtask; runs it as a nested step (message type "handoff") and returns the result

Nested steps run at depth+1. Depth and delegation cycles are refused with an explanation the model can act on;
the task-wide budget/turn/timeout guardrails still abort the task.
"""

from collections import Counter
from typing import Any

from app import db
from app.orchestrator.executor import create_step_row, execute_step
from app.runtime.agent_runtime import ExtraTool, StepContext
from app.runtime.context import TaskRun
from app.runtime.guardrails import GuardrailExceeded, check_delegation_cycle
from app.services import agents as agent_svc

ASK_ITERATIONS = 6


def _schema(props: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


ASK_TOOL = {
    "name": "ask_agent",
    "description": "Ask another agent a focused question and wait for its answer. Use when you need expertise "
    "outside your own skills.",
    "parameters": _schema(
        {"agent_id": {"type": "string"}, "question": {"type": "string"},
         "context": {"type": "string", "description": "material the agent needs to answer"}},
        ["agent_id", "question"],
    ),  # fmt: skip
}
DELEGATE_TOOL = {
    "name": "delegate_to_agent",
    "description": "Hand off a well-defined subtask to another agent and receive its result.",
    "parameters": _schema(
        {"agent_id": {"type": "string"}, "task": {"type": "string"},
         "context": {"type": "string", "description": "inputs the agent needs"}},
        ["agent_id", "task"],
    ),  # fmt: skip
}
NOTE = """You are part of a team working on one task, coordinated by the Super Agent.
Team members on this task:
{roster}
Other agents in the repository you may consult:
{others}

{tools}
Only collaborate when it clearly helps; do your own step's work yourself. Use agent ids exactly as listed."""


async def collaboration_for(run: TaskRun, plan: dict[str, Any]):
    async with db.SessionLocal() as s:
        all_agents = await agent_svc.list_agents(s)
    team_ids = list(dict.fromkeys(st["agent_id"] for st in plan["steps"]))
    names = {a.id: a.name for a in all_agents}
    roster = "\n".join(
        f"- {st['agent_id']} ({names.get(st['agent_id'], st.get('agent_name'))}): step {st['id']}: {st['instruction'][:160]}"
        for st in plan["steps"]
    )
    others = "\n".join(f"- {a.id} ({a.name}): {a.role[:120]}" for a in all_agents if a.id not in team_ids)[:3000] or "(none)"
    counters: Counter = Counter()
    max_depth = run.settings.max_depth

    def note_for(depth: int) -> str:
        tools = ("Collaboration tools: ask_agent, delegate_to_agent."
                 if depth < max_depth else
                 "You cannot ask or delegate to other agents (delegation depth limit reached).")  # fmt: skip
        return NOTE.format(roster=roster, others=others, tools=tools)

    def factory(ctx: StepContext) -> dict[str, ExtraTool]:
        caller = ctx.chain[-1]

        async def nested(args: dict[str, Any], kind: str) -> str:
            target = str(args.get("agent_id", ""))
            text = str(args.get("question" if kind == "ask" else "task", "")).strip()
            if not text:
                return "Error: empty request"
            try:
                async with db.SessionLocal() as s:
                    target_agent = await agent_svc.get_agent(s, target)
            except Exception:
                return f"Error: unknown agent_id {target!r}. Valid ids: {', '.join(names)}"
            try:
                run.budget.check_depth(ctx.depth + 1)
                check_delegation_cycle(ctx.chain, target)
            except GuardrailExceeded as e:
                await run.emit("guardrail", kind=e.kind, message=str(e), agent_id=caller, step_id=ctx.step_id)
                return f"Refused by guardrail: {e}. Do this part yourself."
            counters[ctx.step_id] += 1
            sub_id = f"{ctx.step_id}.{'q' if kind == 'ask' else 'd'}{counters[ctx.step_id]}"
            caller_name = names.get(caller, caller)
            if kind == "ask":
                instruction = f"{caller_name} asks you: {text}\nAnswer directly and concisely."
            else:
                instruction = f"{caller_name} delegated this subtask to you: {text}"
            row = await create_step_row(run, sub_id, target, target_agent.version, instruction,
                                        parent_step_id=ctx.step_id, depth=ctx.depth + 1)  # fmt: skip
            res = await execute_step(
                run,
                step_row_id=row,
                step_id=sub_id,
                agent_id=target,
                agent_version=None,
                instruction=instruction,
                context=str(args.get("context", "")),
                depth=ctx.depth + 1,
                chain=ctx.chain,
                requester=caller,
                message_type="request" if kind == "ask" else "handoff",
                tools_factory=factory,
                collaboration_note=note_for(ctx.depth + 1),
                max_iterations=ASK_ITERATIONS if kind == "ask" else None,
            )
            return res.output if res.success else f"{target_agent.name} could not complete it: {res.error}"

        async def ask(args):
            return await nested(args, "ask")

        async def delegate(args):
            return await nested(args, "delegate")

        tools: dict[str, ExtraTool] = {}
        if ctx.depth < max_depth:
            tools["ask_agent"] = ExtraTool(ASK_TOOL, ask)
            tools["delegate_to_agent"] = ExtraTool(DELEGATE_TOOL, delegate)
        return tools

    return factory, note_for(0)
