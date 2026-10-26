"""Langfuse tracing: one trace per task, built from the task's event stream plus every model call.

Trace layout (observation types in brackets):

    task [agent]                       input: the requirement, output: the final answer
    ├─ guards · input [guardrail]      each content guard's verdict
    ├─ analyze [generation]            the Super Agent's model call (full messages and answer)
    ├─ analysis [chain]                subtasks, capabilities, dependencies
    ├─ match · t1 → reuse Menu Agent   the reuse/create decision with scores and candidates
    ├─ plan [chain]
    ├─ step t1 · Menu Agent [agent]    instruction → output, tokens and cost
    │   ├─ sandbox af-agt-… working    AX actor waking / working / idle
    │   ├─ thought [event]             what the agent said between tool calls
    │   └─ write_file [tool]           arguments → result
    ├─ step t2 · Grocery Agent [agent]
    └─ synthesize [generation]

Events are handed to a background worker through a queue, so tracing never slows a task down, and any
Langfuse error is logged and ignored. Tracing is on when LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY and
LANGFUSE_HOST are set, either in the environment or in the file named by AF_LANGFUSE_ENV_FILE
(default ~/.ax-demo-secrets/langfuse.env, written by observability/langfuse/start.sh).
"""

import asyncio
import contextvars
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

# The task whose work is running in this asyncio context (set by TaskRun), so model calls join its trace.
current_task_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("af_task_id", default=None)

MAX_TEXT = 100_000  # Langfuse accepts large fields; keep single values bounded anyway


def _load_settings() -> dict[str, str] | None:
    keys = ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST")
    env = {k: os.environ.get(k, "") for k in keys}
    if not all(env.values()):
        path = Path(os.environ.get("AF_LANGFUSE_ENV_FILE", "~/.ax-demo-secrets/langfuse.env")).expanduser()
        if path.is_file():
            for line in path.read_text().splitlines():
                k, _, v = line.strip().partition("=")
                if k in keys and not env[k]:
                    env[k] = v.strip()
    return env if all(env.values()) else None


def _clip(value: Any) -> Any:
    if isinstance(value, str) and len(value) > MAX_TEXT:
        return value[:MAX_TEXT] + f"\n…[{len(value) - MAX_TEXT} more characters]"
    return value


@dataclass
class _TaskTrace:
    root: Any
    trace_id: str
    steps: dict[str, Any] = field(default_factory=dict)
    tools: dict[str, Any] = field(default_factory=dict)
    synth: Any = None
    agent_names: dict[str, str] = field(default_factory=dict)


class LangfuseTracer:
    def __init__(self):
        self._settings = _load_settings()
        self._client = None
        self._queue: asyncio.Queue | None = None
        self._worker: asyncio.Task | None = None
        self._tasks: dict[str, _TaskTrace] = {}

    # ---------- public API ----------

    @property
    def enabled(self) -> bool:
        return self._settings is not None

    @property
    def host(self) -> str | None:
        return self._settings["LANGFUSE_HOST"].rstrip("/") if self._settings else None

    def trace_id(self, task_id: str) -> str | None:
        if not self.enabled:
            return None
        from langfuse import Langfuse

        return Langfuse.create_trace_id(seed=task_id)

    def trace_url(self, task_id: str, project_id: str = "agent-factory") -> str | None:
        tid = self.trace_id(task_id)
        return f"{self.host}/project/{project_id}/traces/{tid}" if tid else None

    def on_event(self, task_id: str, type: str, data: dict[str, Any]) -> None:
        """Called for every task event (non-blocking)."""
        self._put(("event", task_id, type, data))

    def on_generation(self, *, name: str, model: str, messages: list[dict[str, Any]], output: str,
                      tokens_in: int, tokens_out: int, cost_usd: float, task_id: str | None = None,
                      error: str | None = None) -> None:  # fmt: skip
        """Called after every model call that belongs to a task (non-blocking)."""
        task_id = task_id or current_task_id.get()
        if task_id:
            self._put(("generation", task_id, name, {
                "model": model, "messages": messages, "output": output, "tokens_in": tokens_in,
                "tokens_out": tokens_out, "cost_usd": cost_usd, "error": error,
            }))  # fmt: skip

    async def aclose(self) -> None:
        if self._worker:
            await self._queue.join()
            self._worker.cancel()
        if self._client:
            await asyncio.to_thread(self._client.flush)

    # ---------- internals ----------

    def _put(self, item: tuple) -> None:
        if not self.enabled:
            return
        try:
            if self._queue is None:
                self._queue = asyncio.Queue(maxsize=50_000)
                self._worker = asyncio.get_running_loop().create_task(self._run())
            self._queue.put_nowait(item)
        except (RuntimeError, asyncio.QueueFull):
            pass  # no running loop or a backlog: drop the observation rather than slow the task

    async def _run(self) -> None:
        while True:
            item = await self._queue.get()
            try:
                if item[0] == "event":
                    await self._handle_event(*item[1:])
                else:
                    await self._handle_generation(*item[1:])
            except Exception:
                log.warning("Langfuse tracing failed for %s", item[:3], exc_info=True)
            finally:
                self._queue.task_done()

    def _lf(self):
        if self._client is None:
            from langfuse import Langfuse

            s = self._settings
            self._client = Langfuse(public_key=s["LANGFUSE_PUBLIC_KEY"], secret_key=s["LANGFUSE_SECRET_KEY"],
                                    host=s["LANGFUSE_HOST"], environment="agent-factory")  # fmt: skip
        return self._client

    async def _trace(self, task_id: str) -> _TaskTrace:
        t = self._tasks.get(task_id)
        if t:
            return t
        from langfuse import LangfuseOtelSpanAttributes as A

        from app import db
        from app.models import Task

        requirement, meta = "", {"task_id": task_id}
        async with db.SessionLocal() as s:
            task = await s.get(Task, task_id)
            if task:
                requirement = task.requirement
                meta.update(require_approval=task.require_approval, rerun_of=task.rerun_of)
        lf = self._lf()
        tid = lf.create_trace_id(seed=task_id)
        root = lf.start_observation(trace_context={"trace_id": tid}, name="task", as_type="agent",
                                   input=requirement, metadata=meta)  # fmt: skip
        otel = root._otel_span
        otel.set_attribute(A.TRACE_NAME, (requirement or task_id)[:120])
        otel.set_attribute(A.TRACE_SESSION_ID, task_id)
        otel.set_attribute(A.TRACE_TAGS, ["agent-factory"])
        t = _TaskTrace(root=root, trace_id=tid)
        self._tasks[task_id] = t
        return t

    async def _agent_name(self, t: _TaskTrace, agent_id: str) -> str:
        if agent_id in t.agent_names:
            return t.agent_names[agent_id]
        name = agent_id
        try:
            from app import db
            from app.models import Agent, AgentVersion

            async with db.SessionLocal() as s:
                a = await s.get(Agent, agent_id)
                if a:
                    v = await s.get(AgentVersion, (agent_id, a.latest_version))
                    name = getattr(v, "name", None) or name
        except Exception:
            pass
        t.agent_names[agent_id] = name
        return name

    async def _step_row(self, task_id: str, step_id: str):
        from sqlalchemy import select

        from app import db
        from app.models import TaskStep

        async with db.SessionLocal() as s:
            rows = (await s.execute(select(TaskStep).where(TaskStep.task_id == task_id, TaskStep.step_id == step_id)
                                    .order_by(TaskStep.id.desc()))).scalars().all()  # fmt: skip
            return rows[0] if rows else None

    def _parent(self, t: _TaskTrace, step_id: str | None):
        if step_id and step_id in t.steps:
            return t.steps[step_id]
        if step_id and "." in step_id:  # delegated sub-step, e.g. t1.d1 -> t1
            parent = step_id.rsplit(".", 1)[0]
            if parent in t.steps:
                return t.steps[parent]
        return t.root

    async def _handle_generation(self, task_id: str, name: str, d: dict[str, Any]) -> None:
        t = await self._trace(task_id)
        parent = t.synth if (name == "synthesize" and t.synth) else t.root
        g = parent.start_observation(
            name=name, as_type="generation", model=d["model"],
            input=[{**m, "content": _clip(m.get("content"))} for m in d["messages"]],
            output=_clip(d["output"]),
            usage_details={"input": d["tokens_in"], "output": d["tokens_out"]},
            cost_details={"total": d["cost_usd"]},
            level="ERROR" if d.get("error") else None, status_message=d.get("error"),
        )  # fmt: skip
        g.end()

    async def _handle_event(self, task_id: str, type: str, d: dict[str, Any]) -> None:
        t = await self._trace(task_id)
        root = t.root

        if type == "guard_check":
            results = d.get("results") or []
            flagged = [r for r in results if str(r.get("verdict", "")).lower() not in ("pass", "passed", "ok", "")]
            root.start_observation(name=f"guards · {d.get('stage', '')}", as_type="guardrail",
                                   input={"stage": d.get("stage")}, output=results,
                                   level="WARNING" if flagged else None).end()  # fmt: skip
        elif type == "analysis":
            a = d.get("analysis") or {}
            root.start_observation(name="analysis", as_type="chain", output=a,
                                   metadata={"mode": a.get("mode")}).end()  # fmt: skip
        elif type == "decision":
            x = d.get("decision") or {}
            t.agent_names[x.get("agent_id", "")] = x.get("agent_name", "")
            root.start_observation(
                name=f"match · {x.get('subtask_id')} → {x.get('action')} {x.get('agent_name')}", as_type="evaluator",
                output=x, metadata={"action": x.get("action"), "score": x.get("score"), "threshold": x.get("threshold")},
            ).end()  # fmt: skip
        elif type == "plan":
            p = d.get("plan") or {}
            for st in p.get("steps") or []:
                if st.get("agent_id") and st.get("agent_name"):
                    t.agent_names[st["agent_id"]] = st["agent_name"]
            root.start_observation(name="plan", as_type="chain", output=p,
                                   metadata={"strategy": p.get("strategy") or p.get("mode")}).end()  # fmt: skip
        elif type in ("approval_required", "approval_resolved"):
            label = "approval requested" if type == "approval_required" else (
                "approved" if d.get("approved") else "rejected")
            root.create_event(name=label, output=d)
        elif type == "agent_created":
            a = d.get("agent") or {}
            root.create_event(name=f"agent created · {a.get('name') or a.get('id')}", output=a)
        elif type == "step_status":
            await self._step(task_id, t, d)
        elif type == "step_retry":
            self._parent(t, d.get("step_id")).create_event(name="retry", output=d, level="WARNING")
        elif type == "agent_thought":
            self._parent(t, d.get("step_id")).create_event(name="thought", output=_clip(d.get("content")))
        elif type == "tool_call":
            parent = self._parent(t, d.get("step_id"))
            tool = parent.start_observation(name=d.get("tool") or "tool", as_type="tool",
                                            input=d.get("arguments") or d.get("args"))  # fmt: skip
            t.tools[d.get("call_id") or f"{d.get('step_id')}:{d.get('tool')}"] = tool
        elif type == "tool_result":
            tool = t.tools.pop(d.get("call_id") or f"{d.get('step_id')}:{d.get('tool')}", None)
            if tool:
                result = d.get("result") if "result" in d else d.get("output")
                tool.update(output=_clip(result), level="ERROR" if d.get("error") else None)
                tool.end()
        elif type == "actor_activity":
            self._parent(t, d.get("step_id")).create_event(
                name=f"sandbox {d.get('actor')} · {d.get('activity')}", metadata=d)  # fmt: skip
        elif type == "guardrail":
            root.create_event(name="run limit", output=d, level="WARNING")
        elif type == "synthesizing":
            t.synth = root.start_observation(name="synthesize", as_type="chain")
        elif type == "task_status":
            root.update(metadata={"status": d.get("status")})
        elif type == "task_end":
            await self._end(task_id, t, d)

    async def _step(self, task_id: str, t: _TaskTrace, d: dict[str, Any]) -> None:
        step_id, status = d.get("step_id"), d.get("status")
        agent = await self._agent_name(t, d.get("agent_id", ""))
        if status == "running" and step_id not in t.steps:
            row = await self._step_row(task_id, step_id)
            parent = self._parent(t, step_id) if "." in (step_id or "") else t.root
            t.steps[step_id] = parent.start_observation(
                name=f"step {step_id} · {agent}", as_type="agent",
                input=_clip(row.instruction if row else None),
                metadata={"agent_id": d.get("agent_id"), "agent": agent, "depth": d.get("depth"),
                          "depends_on": row.depends_on if row else None},
            )  # fmt: skip
        elif status in ("completed", "failed", "skipped"):
            span = t.steps.pop(step_id, None)
            row = await self._step_row(task_id, step_id)
            if span is None:  # skipped steps never started
                span = t.root.start_observation(name=f"step {step_id} · {agent}", as_type="agent")
            usage = {}
            if row:
                usage = dict(usage_details={"input": row.tokens_in, "output": row.tokens_out},
                             cost_details={"total": row.cost_usd})  # fmt: skip
            span.update(output=_clip((row.output if row else None) or d.get("output")),
                        level="ERROR" if status == "failed" else ("WARNING" if status == "skipped" else None),
                        status_message=d.get("error") or (status if status != "completed" else None),
                        metadata={"status": status, "sandbox": row.ax if row else None}, **usage)  # fmt: skip
            span.end()
        elif status == "awaiting_review":
            self._parent(t, step_id).create_event(name="waiting for human review", output=d)

    async def _end(self, task_id: str, t: _TaskTrace, d: dict[str, Any]) -> None:
        from langfuse import LangfuseOtelSpanAttributes as A

        from app import db
        from app.models import Task

        status = d.get("status")
        totals = {}
        async with db.SessionLocal() as s:
            task = await s.get(Task, task_id)
            if task:
                totals = {"tokens_in": task.tokens_in, "tokens_out": task.tokens_out, "cost_usd": task.cost_usd}
        if t.synth:
            t.synth.end()
        for span in [*t.tools.values(), *t.steps.values()]:
            span.end()
        t.root._otel_span.set_attribute(A.TRACE_TAGS, ["agent-factory", f"status:{status}"])
        t.root.update(output=_clip(d.get("output") or d.get("error")),
                      level="ERROR" if status in ("failed", "blocked") else None,
                      status_message=d.get("error"), metadata={"status": status, **totals})  # fmt: skip
        t.root.end()
        self._tasks.pop(task_id, None)
        await asyncio.to_thread(self._lf().flush)


tracer = LangfuseTracer()
