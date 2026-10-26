"""Run one agent step as an AX Task: Claude Code in an Agent Substrate gVisor sandbox, working on a git repo.

The sandbox's progress (AX-STEP / AX-SAY / AX-DIFF lines and Claude Code's stream-json events) is turned into
the same events the in-process runtime emits, so the live timeline, graph and step status work unchanged.
When the agent's change is ready and it is going to push, the step waits for a human decision
(push / commit without pushing / reject); meanwhile the sandbox is suspended so it holds no CPU or RAM.
"""

import asyncio
import contextlib
import json
import logging
import time
import uuid
from typing import Any

from app import db
from app.ax import secrets
from app.ax.client import AXClient, AXError
from app.ax.manifest import EGRESS_POLICY, ax_name, build_task
from app.llm.gateway import Usage
from app.models import Task
from app.runtime.agent_runtime import AgentResult, StepContext
from app.runtime.context import TaskRun
from app.services.agents import ResolvedAgent

log = logging.getLogger(__name__)

POLL_SECONDS = 2.0
START_TIMEOUT = 120.0  # seconds for the sandbox to come up
PARK_DELAY = 5.0  # seconds a sandbox waiting for review stays up before it is suspended
MAX_DIFF_LINES = 400
DECISIONS = ("push", "nopush", "reject")

# (task_id, step_id) -> future resolved with "push" | "nopush" | "reject"
_reviews: dict[tuple[str, str], asyncio.Future] = {}
# (task_id, step_id) -> sandbox name, for pause/suspend/resume from the UI
_sandboxes: dict[tuple[str, str], tuple[str, AXClient]] = {}


def decide(task_id: str, step_id: str, decision: str) -> bool:
    fut = _reviews.get((task_id, step_id))
    if fut is None or fut.done() or decision not in DECISIONS:
        return False
    fut.set_result(decision)
    return True


async def sandbox_action(task_id: str, step_id: str, action: str) -> None:
    entry = _sandboxes.get((task_id, step_id))
    if entry is None:
        raise AXError("this step has no running sandbox")
    name, client = entry
    await client.actor_action(name, action)


def _short(v: Any, n: int = 600) -> Any:
    if isinstance(v, str):
        return v if len(v) <= n else v[:n] + "…"
    if isinstance(v, dict):
        return {k: _short(x, n) for k, x in v.items()}
    return v


class _Step:
    """State of one AX step, mirrored to TaskStep.ax and streamed as `ax_status` events."""

    def __init__(self, run: TaskRun, agent: ResolvedAgent, ctx: StepContext, name: str, branch: str, push: bool):
        self.run, self.agent, self.ctx = run, agent, ctx
        self.state: dict[str, Any] = {
            "name": name, "branch": branch, "push": push, "phase": "launching", "actor": None, "node": None,
            "pod": None, "nodes": [], "diffstat": None, "verdict": None, "decision": None, "pushed": None,
            "result": None, "error": None, "diff": [],
        }  # fmt: skip
        self.final_text = ""
        self.done: str | None = None
        self.failed: str | None = None
        self.seen: set[str] = set()

    async def publish(self, **changes: Any) -> None:
        self.state.update(changes)
        if self.ctx.step_row_id is not None:
            await self.run.update_step(self.ctx.step_row_id, ax=dict(self.state))
        compact = {k: v for k, v in self.state.items() if k != "diff"}
        await self.run.emit("ax_status", step_id=self.ctx.step_id, agent_id=self.agent.id, ax=compact)

    async def thought(self, text: str) -> None:
        await self.run.emit("agent_thought", agent_id=self.agent.id, step_id=self.ctx.step_id, content=_short(text, 1500))

    async def handle(self, raw: str) -> None:
        if raw in self.seen:
            return
        self.seen.add(raw)
        try:
            rec = json.loads(raw)
        except ValueError:
            return
        if not isinstance(rec, dict):
            return
        msg = rec.get("message")
        if isinstance(msg, str):
            if msg.startswith("AX-STEP:"):
                marker, _, rest = msg[len("AX-STEP:"):].strip().partition(" ")
                await self.on_step(marker, rest.strip())
            elif msg.startswith("AX-SAY:"):
                await self.thought(msg[len("AX-SAY:"):].strip())
            elif msg.startswith("AX-DIFF:"):
                if len(self.state["diff"]) < MAX_DIFF_LINES:
                    self.state["diff"].append(msg[len("AX-DIFF: "):])
            elif "task command exited" in msg and not self.done:
                self.failed = self.failed or f"the agent stopped: {msg[:200]}"
            return
        kind = rec.get("type")
        if kind == "assistant" and isinstance(msg, dict):
            for part in msg.get("content", []):
                if part.get("type") == "text" and part.get("text", "").strip():
                    await self.thought(part["text"])
                elif part.get("type") == "tool_use":
                    await self.run.emit("tool_call", agent_id=self.agent.id, step_id=self.ctx.step_id,
                                        tool=part.get("name"), call_id=part.get("id"), args=_short(part.get("input") or {}))  # fmt: skip
        elif kind == "user" and isinstance(msg, dict):
            for part in msg.get("content", []):
                if isinstance(part, dict) and part.get("type") == "tool_result":
                    content = part.get("content")
                    if isinstance(content, list):
                        content = "\n".join(c.get("text", "") for c in content if isinstance(c, dict))
                    await self.run.emit("tool_result", agent_id=self.agent.id, step_id=self.ctx.step_id,
                                        call_id=part.get("tool_use_id"), tool="", result=_short(str(content or ""), 2000))  # fmt: skip
        elif kind == "result":
            self.final_text = str(rec.get("result") or self.final_text)
            u = rec.get("usage") or {}
            usage = Usage(
                tokens_in=(u.get("input_tokens") or 0) + (u.get("cache_read_input_tokens") or 0)
                + (u.get("cache_creation_input_tokens") or 0),
                tokens_out=u.get("output_tokens") or 0,
                cost_usd=float(rec.get("total_cost_usd") or 0.0),
            )  # fmt: skip
            await self.run.charge(usage, self.ctx.step_row_id)

    async def on_step(self, marker: str, rest: str) -> None:
        if marker == "verdict":
            await self.publish(verdict=rest)
            await self.thought(f"AI reviewer: {rest}")
        elif marker == "review":
            await self.publish(phase="awaiting_review", diffstat=rest)
        elif marker == "done":
            self.done = rest or "done"
            pushed = rest.split()[1:3] if rest.startswith("pushed ") else None
            diffstat = rest.rsplit(" · ", 1)[1] if " · " in rest else self.state["diffstat"]
            await self.publish(phase="done", result=rest, diffstat=diffstat,
                               pushed={"sha": pushed[0], "branch": pushed[1]} if pushed else None)
        elif marker == "failed":
            self.failed = f"the sandbox reported a failure at: {rest or 'unknown step'}"
            await self.publish(phase="failed", error=self.failed)
        elif marker in ("clone", "claude", "summary", "ai-review", "approved", "commit", "push", "retry"):
            await self.publish(phase=marker if marker != "retry" else self.state["phase"])
            if marker == "retry":
                await self.thought(f"Retrying ({rest}).")


async def _push_choice(run: TaskRun) -> bool:
    async with db.SessionLocal() as s:
        task = await s.get(Task, run.task_id)
    opt = (task.options or {}).get("ax_push") if task else None
    return run.settings.ax.push_default if opt is None else bool(opt)


async def run_ax_agent(run: TaskRun, agent: ResolvedAgent, instruction: str, ctx: StepContext) -> AgentResult:
    s = run.settings.ax
    if not s.enabled:
        return AgentResult("", False, Usage(), error="this agent runs on AX, which is turned off in Settings")
    push = await _push_choice(run)
    name = f"{ax_name(run.task_id, ctx.step_id)}-{uuid.uuid4().hex[:4]}"[:63]
    branch = f"af/{run.task_id.split('_', 1)[-1]}-{ctx.step_id.replace('.', '-')}-{uuid.uuid4().hex[:4]}"
    prompt = instruction if not ctx.context else f"{instruction}\n\nContext from earlier steps:\n{ctx.context}"
    client = AXClient(s)
    step = _Step(run, agent, ctx, name, branch, push)
    key = (run.task_id, ctx.step_id)
    run.budget.take_turn()
    try:
        try:
            manifest = build_task(name=name, agent=agent, task_id=run.task_id, step_id=ctx.step_id, prompt=prompt,
                                  branch=branch, push=push, settings=s, default_model=run.settings.default_model)  # fmt: skip
        except secrets.SecretError as e:
            return AgentResult("", False, Usage(), error=str(e))
        await step.publish(phase="launching")
        await step.thought(f"Launching an AX sandbox ({name}) to work on {s.repo}.")
        await client.apply(manifest)
        del manifest
        _sandboxes[key] = (name, client)
        deadline = time.monotonic() + START_TIMEOUT
        while not await client.actor_exists(name):
            if time.monotonic() > deadline:
                raise AXError("the sandbox was not created in time")
            await asyncio.sleep(1)
        await client.attach_egress(name, EGRESS_POLICY)
        await _start(client, name, run)
        await step.publish(phase="starting")

        started = False
        while not (step.done or step.failed):
            run.budget.check()
            actor = await client.actor(name)
            if actor is None:
                if started:
                    step.failed = "the sandbox no longer exists"
                    break
            else:
                started = started or actor["state"] in ("RUNNING", "PAUSED", "SUSPENDED")
                nodes = step.state["nodes"]
                if actor["node"] and (not nodes or nodes[-1] != actor["node"]):
                    nodes = [*nodes, actor["node"]]
                if (actor["state"], actor["node"]) != (step.state["actor"], step.state["node"]):
                    await step.publish(actor=actor["state"], node=actor["node"], pod=actor["pod"], nodes=nodes)
                if actor["state"] == "CRASHED":
                    step.failed = f"the sandbox crashed: {actor['crash'] or 'no details'}"
                    break
            for raw in await client.logs(name):
                await step.handle(raw)
            if step.state["phase"] == "awaiting_review" and not step.state["decision"]:
                await _review(run, step, client, name, key)
                continue
            await asyncio.sleep(POLL_SECONDS)
    except AXError as e:
        step.failed = str(e)
    finally:
        _sandboxes.pop(key, None)
        _reviews.pop(key, None)
        if not s.keep_finished:
            with contextlib.suppress(Exception):
                await asyncio.shield(client.delete(name))

    if step.failed:
        await step.publish(phase="failed", error=step.failed)
        return AgentResult(step.final_text, False, Usage(), error=step.failed)
    return AgentResult(_output(step, s.repo), True, Usage())


async def _start(client: AXClient, name: str, run: TaskRun) -> None:
    """Start the sandbox, waiting for room on a worker when the cluster is full."""
    while True:
        try:
            await client.start(name)
            return
        except AXError as e:
            if "no worker has room" not in str(e):
                raise
            run.budget.check()
            await asyncio.sleep(10)


async def _review(run: TaskRun, step: _Step, client: AXClient, name: str, key: tuple[str, str]) -> None:
    """Wait for a human decision; the sandbox is suspended meanwhile and resumed to carry it out."""
    ctx = step.ctx
    fut = asyncio.get_running_loop().create_future()
    _reviews[key] = fut
    if ctx.step_row_id is not None:
        await run.update_step(ctx.step_row_id, status="awaiting_review")
    await run.emit("step_status", step_id=ctx.step_id, agent_id=step.agent.id, status="awaiting_review", depth=ctx.depth)
    verdict = f"\nAI reviewer: {step.state['verdict']}" if step.state["verdict"] else ""
    await run.send(step.agent.id, "user", "request",
                   f"My change is ready for review ({step.state['diffstat']}).{verdict}\n"
                   "Approve to commit and push it, approve without pushing, or reject it.",
                   kind="review", step_id=ctx.step_id)  # fmt: skip
    parked = False
    if run.settings.ax.suspend_while_waiting:
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.shield(fut), PARK_DELAY)
        if not fut.done():
            with contextlib.suppress(AXError):
                await client.actor_action(name, "suspend")
                parked = True
                await step.publish(actor="SUSPENDED")
                await step.thought("Suspended to storage while waiting for review (holds no CPU or RAM).")
    decision = await fut
    run.budget.deadline = time.monotonic() + run.settings.task_timeout_s  # waiting for a human doesn't count
    await run.send("user", step.agent.id, "response",
                   {"push": "Approved: commit and push.", "nopush": "Approved: commit, don't push.",
                    "reject": "Rejected."}[decision], kind="review", step_id=ctx.step_id)  # fmt: skip
    await step.publish(decision=decision, phase="approved" if decision != "reject" else "rejected")
    if ctx.step_row_id is not None:
        await run.update_step(ctx.step_row_id, status="running")
    await run.emit("step_status", step_id=ctx.step_id, agent_id=step.agent.id, status="running", depth=ctx.depth)
    if decision == "reject":
        step.failed = "the change was rejected in review"
        return
    if parked or (await client.actor(name) or {}).get("state") in ("SUSPENDED", "PAUSED"):
        while True:
            try:
                await client.actor_action(name, "resume")
                break
            except AXError as e:
                if "no worker has room" not in str(e):
                    raise
                await asyncio.sleep(10)
    for attempt in range(4):  # the guest services can take a moment after a resume
        try:
            await client.write_file(name, "/tmp/ax-approved", decision)
            return
        except AXError:
            if attempt == 3:
                raise
            await asyncio.sleep(3)


def _output(step: _Step, repo: str) -> str:
    st = step.state
    lines = [step.final_text.strip() or "(the agent gave no summary)", "", "---"]
    facts = [f"Ran in AX sandbox `{st['name']}`" + (f" on {', '.join(st['nodes'])}" if st["nodes"] else "")]
    if st["diffstat"]:
        facts.append(f"changes: {st['diffstat']}")
    if st["verdict"]:
        facts.append(f"AI review: {st['verdict']}")
    if st["pushed"]:
        web = "https://" + repo.removesuffix(".git")
        facts.append(f"pushed `{st['pushed']['sha']}` to [{st['pushed']['branch']}]({web}/tree/{st['pushed']['branch']})")
    elif step.done:
        facts.append(step.done.split(" · ")[0])  # "diff only" / "committed, not pushed" (the change summary is above)
    lines.append(" · ".join(facts))
    return "\n".join(lines)
