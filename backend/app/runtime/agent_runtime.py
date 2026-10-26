"""Runs one agent on one instruction: a tool-calling loop over LiteLLM with the agent's skills as tools."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from app.llm.gateway import Usage
from app.runtime.context import TaskRun
from app.runtime.guardrails import GuardrailExceeded
from app.services.agents import ResolvedAgent
from app.skills.builtin import STARTER_SKILLS, TOOL_IMPLS, ToolContext

MAX_AGENT_ITERATIONS = 15
TOOL_TIMEOUT_S = 90

_LIST_FILES_TOOL = {
    "name": "list_files",
    "description": "List files in the task workspace and the shared input folder.",
    "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
}
_FILE_IMPLS = {s["tool_impl"] for s in STARTER_SKILLS if s["id"] in ("read_file", "write_file", "data_analysis")}


@dataclass
class ExtraTool:
    """A tool that isn't a skill, e.g. the collaboration tools (ask_agent, delegate_to_agent)."""

    definition: dict[str, Any]
    handler: Callable[[dict[str, Any]], Awaitable[str]]


@dataclass
class StepContext:
    step_id: str
    step_row_id: int | None = None
    depth: int = 0
    chain: list[str] = field(default_factory=list)  # agent ids from root to this agent (cycle detection)
    context: str = ""  # outputs of upstream steps and available files
    extra_tools: dict[str, ExtraTool] = field(default_factory=dict)
    collaboration_note: str = ""
    max_iterations: int = MAX_AGENT_ITERATIONS


@dataclass
class AgentResult:
    output: str
    success: bool
    usage: Usage
    tool_calls: int = 0
    error: str | None = None


def build_system_prompt(agent: ResolvedAgent, run: TaskRun, step: StepContext) -> str:
    v = agent.version
    parts = [f"You are {v.name}. {v.role}".strip(), v.system_prompt.strip()]
    if agent.skills:
        parts.append("# Skills\n" + "\n\n".join(f"## {s.name}\n{s.instructions}" for s in agent.skills if s.instructions))
    env = [
        f"- You are working on step `{step.step_id}` of a larger task coordinated by a Super Agent.",
        "- Files you write go to a workspace shared with the other agents on this task.",
        "- When you are done, reply with your final answer and no tool calls. It is passed on as-is to the next agent "
        "or to the user, so make it complete and self-contained (do not just say 'see file').",
    ]
    parts.append("# Environment\n" + "\n".join(env))
    if step.collaboration_note:
        parts.append("# Collaboration\n" + step.collaboration_note)
    return "\n\n".join(p for p in parts if p)


def _tools_for(agent: ResolvedAgent, step: StepContext) -> tuple[list[dict], dict[str, Callable]]:
    defs: list[dict] = []
    handlers: dict[str, Callable] = {}
    for s in agent.skills:
        if s.tool and s.tool_impl in TOOL_IMPLS and s.tool["name"] not in handlers:
            defs.append(s.tool)
            handlers[s.tool["name"]] = ("impl", TOOL_IMPLS[s.tool_impl])
    if any(s.tool_impl in _FILE_IMPLS for s in agent.skills) and "list_files" not in handlers:
        defs.append(_LIST_FILES_TOOL)
        handlers["list_files"] = ("impl", TOOL_IMPLS["list_files"])
    for name, et in step.extra_tools.items():
        defs.append(et.definition)
        handlers[name] = ("extra", et.handler)
    return defs, handlers


def _short(v: Any, n: int = 600) -> Any:
    if isinstance(v, str):
        return v if len(v) <= n else v[:n] + "…"
    if isinstance(v, dict):
        return {k: _short(x, n) for k, x in v.items()}
    return v


async def run_agent(run: TaskRun, agent: ResolvedAgent, instruction: str, step: StepContext) -> AgentResult:
    v = agent.version
    model = v.model or run.settings.default_model
    tools, handlers = _tools_for(agent, step)
    user = instruction if not step.context else f"{instruction}\n\n# Context from the task so far\n{step.context}"
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": build_system_prompt(agent, run, step)},
        {"role": "user", "content": user},
    ]
    usage = Usage()
    n_calls = 0
    tool_ctx = ToolContext(task_id=run.task_id, agent_id=agent.id, workspace=run.workspace)
    last_content = ""
    from app.services.proxy_sync import proxy_sync

    proxy_key = await proxy_sync.agent_key(agent.id)  # attribute this agent's calls to it in the LiteLLM Proxy

    for i in range(step.max_iterations):
        run.budget.take_turn()
        if i == step.max_iterations - 1 and i > 0:
            messages.append({"role": "user", "content": "Step limit reached. Give your final answer now without calling any tools."})
        resp = await run.gateway.complete(
            model=model,
            messages=messages,
            tools=tools or None,
            temperature=v.temperature,
            reasoning_effort=run.settings.reasoning_effort,
            purpose="agent",
            mock_hint={"agent_id": agent.id, "agent_name": v.name},
            proxy_key=proxy_key,
            tags=[f"agent:{agent.id}", f"task:{run.task_id}"],
        )
        usage.add(resp.usage)
        await run.charge(resp.usage, step.step_row_id)
        messages.append(resp.message)
        last_content = resp.content or last_content

        if not resp.tool_calls:
            return AgentResult(output=resp.content, success=True, usage=usage, tool_calls=n_calls)

        if resp.content.strip():
            await run.emit("agent_thought", agent_id=agent.id, step_id=step.step_id, content=_short(resp.content, 1500))

        async def call(tc):
            if tc.parse_error:
                return f"Error: tool arguments were not valid JSON ({tc.parse_error}). Retry with valid JSON."
            if tc.name not in handlers:
                return f"Error: unknown tool {tc.name}. Available: {', '.join(handlers)}"
            run.budget.check_tool_loop(agent.id, tc.name, tc.arguments)
            await run.emit("tool_call", agent_id=agent.id, step_id=step.step_id, tool=tc.name, call_id=tc.id,
                           args=_short(tc.arguments))  # fmt: skip
            kind, fn = handlers[tc.name]
            try:
                if kind == "impl":
                    out = await asyncio.wait_for(fn(tc.arguments, tool_ctx), TOOL_TIMEOUT_S)
                else:
                    out = await fn(tc.arguments)  # collaboration tools manage their own timeouts
            except GuardrailExceeded:
                raise
            except Exception as e:  # tool failures go back to the model, which can recover
                out = f"Error: {type(e).__name__}: {e}"
            await run.emit("tool_result", agent_id=agent.id, step_id=step.step_id, tool=tc.name, call_id=tc.id,
                           result=_short(out, 2000))  # fmt: skip
            return out

        results = await asyncio.gather(*(call(tc) for tc in resp.tool_calls))
        n_calls += len(resp.tool_calls)
        for tc, out in zip(resp.tool_calls, results):
            messages.append({"role": "tool", "tool_call_id": tc.id, "content": out if isinstance(out, str) else json.dumps(out)})

    return AgentResult(
        output=last_content or "(no final answer)",
        success=bool(last_content),
        usage=usage,
        tool_calls=n_calls,
        error=f"agent hit the iteration limit ({step.max_iterations})",
    )
