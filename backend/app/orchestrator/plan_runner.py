"""Executes a plan as a DAG: steps start as soon as their dependencies finish (independent steps run in parallel,
bounded by settings.max_parallel). A failed step causes its dependants to be skipped."""

import asyncio
from collections.abc import Callable
from typing import Any

from app.db import utcnow
from app.orchestrator.executor import create_step_row, execute_step
from app.runtime.agent_runtime import AgentResult, ExtraTool, StepContext
from app.runtime.context import TaskRun
from app.skills.builtin import ToolContext, list_files

MAX_CONTEXT_PER_DEP = 12_000


def topo_order(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop unknown dependencies and break cycles by keeping only edges to earlier steps."""
    ids = [s["id"] for s in steps]
    for i, s in enumerate(steps):
        s["depends_on"] = [d for d in dict.fromkeys(s.get("depends_on", [])) if d in ids and ids.index(d) < i]
    return steps


def strategy_of(steps: list[dict[str, Any]]) -> str:
    if len(steps) == 1:
        return "single"
    if all(not s["depends_on"] for s in steps):
        return "parallel"
    if all(s["depends_on"] == ([steps[i - 1]["id"]] if i else []) for i, s in enumerate(steps)):
        return "sequential"
    return "dag"


async def run_plan(
    run: TaskRun,
    steps: list[dict[str, Any]],
    tools_factory: Callable[[StepContext], dict[str, ExtraTool]] | None = None,
    collaboration_note: str = "",
) -> dict[str, AgentResult | None]:
    loop = asyncio.get_running_loop()
    futures: dict[str, asyncio.Future] = {s["id"]: loop.create_future() for s in steps}
    rows = {s["id"]: await create_step_row(run, s["id"], s["agent_id"], s.get("agent_version") or 0,
                                           s["instruction"], s["depends_on"]) for s in steps}  # fmt: skip
    names = {s["id"]: s.get("agent_name", s["agent_id"]) for s in steps}

    async def one(st: dict[str, Any]) -> None:
        fut = futures[st["id"]]
        try:
            deps = {d: await futures[d] for d in st["depends_on"]}
            failed = [d for d, r in deps.items() if r is None or not r.success]
            if failed:
                await run.update_step(rows[st["id"]], status="skipped", error=f"dependency failed: {', '.join(failed)}",
                                      finished_at=utcnow())  # fmt: skip
                await run.emit("step_status", step_id=st["id"], agent_id=st["agent_id"], status="skipped", depth=0)
                fut.set_result(None)
                return
            context = "\n\n".join(
                f"## Output of step {d} ({names[d]})\n{_clip(r.output)}" for d, r in deps.items()
            )
            files = await list_files({}, ToolContext(run.task_id, st["agent_id"], run.workspace))
            if files != "(no files)":
                context += f"\n\n## Files available\n{files}"
            async with run.semaphore:
                res = await execute_step(
                    run,
                    step_row_id=rows[st["id"]],
                    step_id=st["id"],
                    agent_id=st["agent_id"],
                    agent_version=None,
                    instruction=st["instruction"],
                    context=context.strip(),
                    tools_factory=tools_factory,
                    collaboration_note=collaboration_note,
                )
            fut.set_result(res)
        except BaseException:
            if not fut.done():
                fut.set_result(None)
            raise

    tasks = [asyncio.create_task(one(s)) for s in steps]
    try:
        await asyncio.gather(*tasks)
    except BaseException:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    return {sid: f.result() for sid, f in futures.items()}


def _clip(s: str, n: int = MAX_CONTEXT_PER_DEP) -> str:
    return s if len(s) <= n else s[:n] + "\n…[truncated]"
