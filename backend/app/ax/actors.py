"""AX mode: the Super Agent and every agent run as long-lived AX actors (one gVisor sandbox each).

The backend stays the coordinator (database, agent library, guards, live events). It reaches actors over HTTP
through Agent Substrate's atenet router (a port-forward it manages), which resumes a suspended actor before
forwarding a request. Actors are created on first use and suspended after `idle_suspend_seconds` without work.
"""

import asyncio
import contextlib
import logging
import socket
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

import httpx

from app.ax import secrets
from app.ax.client import AXClient, AXError
from app.ax.manifest import claude_model
from app.config import config
from app.llm.gateway import LLMError, LLMGateway, LLMResponse, Usage
from app.runtime.agent_runtime import AgentResult, StepContext
from app.runtime.context import TaskRun
from app.schemas import AXSettings
from app.services.agents import ResolvedAgent

log = logging.getLogger(__name__)

SUPER_AGENT_ACTOR = "af-super-agent"
SUPER_AGENT_PURPOSES = {"analyze", "rerank", "design_agent", "synthesize"}
POLL_SECONDS = 1.0
READY_TIMEOUT = 180.0
ACTOR_EGRESS = Path(__file__).with_name("actor-egress-policy.yaml")


def actor_name(agent_id: str) -> str:
    return ("af-" + agent_id.replace("_", "-").lower())[:63].rstrip("-")


def ax_mode(settings) -> bool:
    return bool(settings.ax.enabled and settings.ax.run_all_agents)


class ActorPool:
    def __init__(self):
        self.transport: httpx.AsyncBaseTransport | None = None  # tests route requests to in-process actors
        self.client_factory = AXClient  # tests swap in a fake CLI
        self.active: Counter = Counter()
        self.last_used: dict[str, float] = {}
        self.activity: dict[str, dict[str, Any]] = {}  # actor -> what it is doing now (for dashboards)
        self.known: set[str] = set()  # actors created and ready in this process
        self._locks: dict[str, asyncio.Lock] = {}
        self._forward: asyncio.subprocess.Process | None = None
        self._forward_lock = asyncio.Lock()
        self._suspender: asyncio.Task | None = None
        self.settings: AXSettings | None = None

    # ---------- router access ----------

    async def base_url(self, s: AXSettings) -> str:
        if self.transport is not None:
            return "http://actors"
        url = f"http://127.0.0.1:{s.router_port}"
        async with self._forward_lock:
            if _port_open(s.router_port):
                return url
            if self._forward and self._forward.returncode is None:
                self._forward.kill()
            self._forward = await asyncio.create_subprocess_exec(
                str(Path(s.kubectl_bin).expanduser()), "--context", s.context, "-n", "ate-system", "port-forward",
                "svc/atenet-router", f"{s.router_port}:80",
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )  # fmt: skip
            for _ in range(50):
                if _port_open(s.router_port):
                    return url
                await asyncio.sleep(0.2)
        raise AXError("could not reach the atenet router (kubectl port-forward failed)")

    async def http(self, s: AXSettings, name: str, timeout: float = 60) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=await self.base_url(s), transport=self.transport, timeout=timeout,
                                 headers={"ate-target-actor": f"{s.atespace}/{name}"})  # fmt: skip

    # ---------- lifecycle ----------

    async def ensure(self, s: AXSettings, name: str, role: str, label: str) -> None:
        """Make sure the actor exists and answers; create it on first use."""
        self.settings = s
        self._start_suspender()
        if name in self.known:
            return
        lock = self._locks.setdefault(name, asyncio.Lock())
        async with lock:
            if name in self.known:
                return
            cli = self.client_factory(s)
            if not await cli.actor_exists(name):
                await cli.apply(self.manifest(s, name, role, label))
                deadline = time.monotonic() + 120
                while not await cli.actor_exists(name):
                    if time.monotonic() > deadline:
                        raise AXError(f"actor {name} was not created in time")
                    await asyncio.sleep(1)
                await cli.attach_egress(name, ACTOR_EGRESS)
                await cli.start(name)
            await self._wait_ready(s, name)
            self.known.add(name)

    def manifest(self, s: AXSettings, name: str, role: str, label: str) -> dict[str, Any]:
        claude_var, claude_token = secrets.claude_env(s.secrets_dir)
        env = {
            "AF_ACTOR_NAME": name, "AF_ROLE": role, "AF_LABEL": label,
            "AF_DATA_DIR": "/workspace/af-data", "AF_WORK_DIR": "/workspace/tasks",
            "AF_EMBEDDINGS": "hash", "AF_SEED": "false", "AF_PLUGIN_SERVER": "false", "AF_WEB_SEARCH": "stub",
            "LITELLM_LOCAL_MODEL_COST_MAP": "True",
            claude_var: claude_token,
            "IS_SANDBOX": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_TELEMETRY": "1",
            "DISABLE_ERROR_REPORTING": "1", "DISABLE_AUTOUPDATER": "1", "API_TIMEOUT_MS": "120000",
        }  # fmt: skip
        return {
            "apiVersion": "ax.io/v1alpha1",
            "kind": "Task",
            "metadata": {"name": name, "atespace": s.atespace},
            "spec": {
                "image": s.runtime_image,
                "command": ["af-actor"],  # the runtime image's runner serves the job API; the command is informational
                "env": [{"name": k, "value": v} for k, v in env.items()],
                "resources": {"requests": {"cpu": "250m", "memory": s.actor_memory},
                              "limits": {"cpu": s.actor_cpu, "memory": s.actor_memory}},  # fmt: skip
            },
        }

    async def _wait_ready(self, s: AXSettings, name: str) -> None:
        deadline = time.monotonic() + READY_TIMEOUT
        last = ""
        while time.monotonic() < deadline:
            try:
                async with await self.http(s, name, timeout=15) as c:
                    r = await c.get("/readyz")
                if r.status_code == 200:
                    return
                last = f"HTTP {r.status_code}"
            except httpx.HTTPError as e:
                last = type(e).__name__
            await asyncio.sleep(2)
        raise AXError(f"actor {name} did not become ready ({last})")

    def acquire(self, name: str) -> None:
        self.active[name] += 1
        self.last_used[name] = time.monotonic()

    def release(self, name: str) -> None:
        self.active[name] -= 1
        self.last_used[name] = time.monotonic()

    def _start_suspender(self) -> None:
        if self._suspender is None or self._suspender.done():
            self._suspender = asyncio.get_running_loop().create_task(self._suspend_idle())

    async def _suspend_idle(self) -> None:
        while True:
            await asyncio.sleep(5)
            with contextlib.suppress(Exception):
                await self.suspend_idle_once()

    async def suspend_idle_once(self) -> list[str]:
        """Suspend actors that have had no work for idle_suspend_seconds; the router resumes them on demand."""
        s = self.settings
        if s is None:
            return []
        suspended, now = [], time.monotonic()
        for name, used in list(self.last_used.items()):
            if self.active[name] > 0 or now - used < s.idle_suspend_seconds:
                continue
            cli = self.client_factory(s)
            with contextlib.suppress(AXError):
                actor = await cli.actor(name)
                # A job may have started while the state was being fetched (likely when idle_suspend_seconds
                # is 0 and calls come back to back): never suspend an actor that has work again.
                if self.active[name] > 0 or self.last_used.get(name) != used:
                    continue
                if actor and actor["state"] == "RUNNING":
                    await cli.actor_action(name, "suspend")
                    suspended.append(name)
                    log.info("suspended idle actor %s", name)
            if self.active[name] == 0 and self.last_used.get(name) == used:
                self.last_used.pop(name, None)
        return suspended

    # ---------- jobs ----------

    async def run_job(self, s: AXSettings, name: str, job: dict[str, Any], on_event=None, budget_check=None,
                      doing: dict[str, Any] | None = None) -> dict[str, Any]:  # fmt: skip
        """Start a job on the actor, stream its events to `on_event`, and return the finished job."""
        self.acquire(name)
        self.activity[name] = {**(doing or {}), "job": job["id"], "since": time.time()}
        try:
            async with await self.http(s, name) as c:
                (await c.post("/jobs", json=job)).raise_for_status()
                seen = 0
                while True:
                    r = await c.get(f"/jobs/{job['id']}", params={"after": seen})
                    r.raise_for_status()
                    data = r.json()
                    for ev in data["events"]:
                        seen += 1
                        if on_event:
                            await on_event(ev, c)
                    if data["status"] in ("done", "failed", "cancelled"):
                        return data
                    if budget_check:
                        try:
                            budget_check()
                        except Exception:
                            with contextlib.suppress(Exception):
                                await c.post(f"/jobs/{job['id']}/cancel")
                            raise
                    await asyncio.sleep(POLL_SECONDS)
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                async with await self.http(s, name, timeout=5) as c:
                    await c.post(f"/jobs/{job['id']}/cancel")
            raise
        finally:
            self.release(name)
            if self.active[name] <= 0:
                self.activity.pop(name, None)

    async def shutdown(self) -> None:
        if self._suspender:
            self._suspender.cancel()
        if self._forward and self._forward.returncode is None:
            self._forward.kill()


pool = ActorPool()


def _port_open(port: int) -> bool:
    with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", port), timeout=0.3):
        return True
    return False


def actor_model(model: str | None, default: str) -> str:
    """Inside actors, models run on the Claude subscription (Claude Code CLI)."""
    m = model or default
    if m.startswith(("claude-code/", "mock/")):
        return m
    return f"claude-code/{claude_model(m) or 'opus'}"


class AXGateway(LLMGateway):
    """The Super Agent's thinking (analysis, matching judge, agent design, synthesis) runs in af-super-agent."""

    def __init__(self, run: TaskRun, base: LLMGateway):
        super().__init__(base.mock)
        self.run, self.base = run, base

    async def complete(self, *, model: str, messages: list[dict[str, Any]], purpose: str = "agent",
                       reasoning_effort: str | None = "medium", max_tokens: int = 16000, **kw) -> LLMResponse:  # fmt: skip
        if purpose not in SUPER_AGENT_PURPOSES or model.startswith("mock/"):
            return await self.base.complete(model=model, messages=messages, purpose=purpose,
                                            reasoning_effort=reasoning_effort, max_tokens=max_tokens, **kw)  # fmt: skip
        s = self.run.settings.ax
        await pool.ensure(s, SUPER_AGENT_ACTOR, "super_agent", "Super Agent")
        await self.run.emit("actor_activity", actor=SUPER_AGENT_ACTOR, agent_id="super_agent", activity=purpose)
        job = {"id": f"job_{uuid.uuid4().hex[:12]}", "kind": "llm", "model": actor_model(model, model),
               "messages": messages, "purpose": purpose, "reasoning_effort": reasoning_effort, "max_tokens": max_tokens}  # fmt: skip
        data = await pool.run_job(s, SUPER_AGENT_ACTOR, job,
                                  doing={"what": purpose, "task_id": self.run.task_id})
        if data["status"] != "done":
            raise LLMError(f"Super Agent actor: {data.get('error') or data['status']}")
        res = data["result"]
        u = Usage(**res["usage"])
        from app.observability.langfuse_tracer import tracer

        tracer.on_generation(task_id=self.run.task_id, name=purpose, model=actor_model(model, model), messages=messages,
                             output=res["content"], tokens_in=u.tokens_in, tokens_out=u.tokens_out,
                             cost_usd=u.cost_usd)  # fmt: skip
        return LLMResponse(content=res["content"], tool_calls=[], message={"role": "assistant", "content": res["content"]},
                           usage=u, model=model)  # fmt: skip


def _agent_payload(agent: ResolvedAgent) -> dict[str, Any]:
    v = agent.version
    return {
        "id": agent.id, "version": v.version, "name": v.name, "role": v.role, "system_prompt": v.system_prompt,
        "model": v.model, "temperature": v.temperature,
        "skills": [{"skill_id": s.skill_id, "version": s.version, "name": s.name, "description": s.description,
                    "tags": s.tags or [], "instructions": s.instructions, "tool": s.tool, "tool_impl": s.tool_impl}
                   for s in agent.skills],
    }  # fmt: skip


def _task_files(run: TaskRun, limit: int = 1_000_000) -> dict[str, str]:
    out, total = {}, 0
    for p in sorted(run.workspace.rglob("*")):
        if p.is_file() and not p.name.startswith("."):
            try:
                text = p.read_text()
            except (UnicodeDecodeError, OSError):
                continue
            total += len(text)
            if total > limit:
                break
            out[str(p.relative_to(run.workspace))] = text
    return out


async def run_actor_agent(run: TaskRun, agent: ResolvedAgent, instruction: str, ctx: StepContext) -> AgentResult:
    """Run one agent step in the agent's own AX actor."""
    s = run.settings.ax
    name = actor_name(agent.id)
    try:
        await run.emit("actor_activity", actor=name, agent_id=agent.id, activity="waking" if name in pool.known else "starting")
        await pool.ensure(s, name, "agent", agent.version.name)
    except (AXError, secrets.SecretError) as e:
        return AgentResult("", False, Usage(), error=f"AX actor {name}: {e}")
    settings = run.settings.model_copy(update={"default_model": actor_model(agent.version.model, run.settings.default_model)})
    payload = _agent_payload(agent)
    payload["model"] = actor_model(agent.version.model, run.settings.default_model)
    b = run.budget
    job = {
        "id": f"job_{uuid.uuid4().hex[:12]}", "kind": "agent", "task_id": run.task_id, "step_id": ctx.step_id,
        "agent": payload, "instruction": instruction, "context": ctx.context,
        "settings": settings.model_dump(mode="json"),
        "limits": {"max_turns": max(1, b.max_turns - b.turns), "max_tokens": b.max_tokens,
                   "max_cost_usd": b.max_cost_usd, "timeout_s": max(10, b.remaining_seconds)},
        "external_tools": [t.definition for t in ctx.extra_tools.values()],
        "collaboration_note": ctx.collaboration_note, "max_iterations": ctx.max_iterations,
        "files": _task_files(run),
    }  # fmt: skip
    await run.emit("actor_activity", actor=name, agent_id=agent.id, activity="working", step_id=ctx.step_id)

    async def on_event(ev: dict[str, Any], c: httpx.AsyncClient) -> None:
        t, d = ev["type"], ev["data"]
        if t == "usage":
            run.budget.take_turn()
            await run.charge(Usage(d["tokens_in"], d["tokens_out"], d["cost_usd"]), ctx.step_row_id)
        elif t == "external_call":
            tool = ctx.extra_tools.get(d["tool"])
            result = await tool.handler(d["args"]) if tool else f"Error: unknown tool {d['tool']}"
            (await c.post(f"/jobs/{job['id']}/tool_results", json={"call_id": d["call_id"], "result": result})).raise_for_status()
        elif t in ("agent_thought", "tool_call", "tool_result"):
            await run.emit(t, **d)

    try:
        data = await pool.run_job(s, name, job, on_event=on_event, budget_check=run.budget.check,
                                  doing={"what": "step", "task_id": run.task_id, "step_id": ctx.step_id,
                                         "instruction": instruction[:160]})
    except (httpx.HTTPError, AXError) as e:
        return AgentResult("", False, Usage(), error=f"AX actor {name}: {type(e).__name__}: {e}")
    finally:
        await run.emit("actor_activity", actor=name, agent_id=agent.id, activity="idle")
    if data["status"] != "done":
        return AgentResult("", False, Usage(), error=f"AX actor {name}: {data.get('error') or data['status']}")
    res = data["result"]
    for rel, content in (res.get("files") or {}).items():  # files the agent wrote, shared with the rest of the task
        p = (run.workspace / rel).resolve()
        if p.is_relative_to(run.workspace.resolve()):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content)
    return AgentResult(res["output"], res["success"], Usage(), tool_calls=res.get("tool_calls", 0), error=res.get("error"))
