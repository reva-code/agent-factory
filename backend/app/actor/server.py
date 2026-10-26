"""Agent Factory actor: the program each AX sandbox runs in AX mode (installed as /usr/local/bin/ax-task-runner).

One long-lived actor per agent ("af-agt-…") plus one for the Super Agent ("af-super-agent"). The coordinator
(the Agent Factory backend) reaches it through Agent Substrate's atenet router, which resumes a suspended actor
before forwarding the request, and suspends the actor again when it has been idle for a while.

Port 80 (the AX runner contract): GET /healthz, GET /readyz. Task metadata is deliberately not served (the task
spec carries the Claude token). Job API:

    POST /jobs                         {id, kind: "llm" | "agent", ...}  -> 202
    GET  /jobs/{id}?after=N            status, new events, and the result once finished
    POST /jobs/{id}/tool_results       {call_id, result}   answer to an external tool call (ask_agent, delegate…)
    POST /jobs/{id}/cancel
    GET  /status                       what this actor is doing
"""

import asyncio
import os
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from app.config import config
from app.llm.gateway import LLMError, LLMGateway, Usage
from app.models import Agent, AgentVersion, SkillVersion
from app.runtime.agent_runtime import ExtraTool, StepContext, run_agent
from app.runtime.guardrails import Budget, GuardrailExceeded
from app.schemas import RuntimeSettings
from app.services.agents import ResolvedAgent

ACTOR = os.environ.get("AF_ACTOR_NAME", "af-actor")
ROLE = os.environ.get("AF_ROLE", "agent")  # "super_agent" | "agent"
WORK = Path(os.environ.get("AF_WORK_DIR", "/workspace/tasks"))
MAX_FILE_BYTES = 200_000

app = FastAPI(title=f"Agent Factory actor {ACTOR}", docs_url=None, redoc_url=None, openapi_url=None)
gateway = LLMGateway()


class Job:
    def __init__(self, job_id: str, kind: str):
        self.id, self.kind = job_id, kind
        self.status = "running"  # running | waiting | done | failed | cancelled
        self.events: list[dict[str, Any]] = []
        self.result: dict[str, Any] | None = None
        self.error: str | None = None
        self.pending: dict[str, asyncio.Future] = {}
        self.task: asyncio.Task | None = None
        self.started = time.time()

    def emit(self, type: str, **data: Any) -> None:
        self.events.append({"seq": len(self.events), "type": type, "data": data, "ts": time.time()})


JOBS: dict[str, Job] = {}


class ActorRun:
    """The slice of TaskRun that run_agent uses, recording events on the job instead of the database."""

    def __init__(self, job: Job, task_id: str, settings: RuntimeSettings, limits: dict[str, Any]):
        self.job, self.task_id, self.settings = job, task_id, settings
        self.gateway = gateway
        self.workspace = WORK / task_id
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.budget = Budget(max_turns=int(limits.get("max_turns", 40)), max_depth=0,
                             max_cost_usd=float(limits.get("max_cost_usd", 2.0)),
                             max_tokens=int(limits.get("max_tokens", 500_000)),
                             deadline=time.monotonic() + float(limits.get("timeout_s", 900)))  # fmt: skip

    async def emit(self, type: str, **data: Any) -> dict[str, Any]:
        self.job.emit(type, **data)
        return {}

    async def charge(self, usage: Usage, step_row_id: int | None = None) -> None:
        self.budget.charge(usage)
        self.job.emit("usage", tokens_in=usage.tokens_in, tokens_out=usage.tokens_out, cost_usd=usage.cost_usd)


class JobIn(BaseModel):
    id: str
    kind: str  # "llm" | "agent"
    # llm
    model: str | None = None
    messages: list[dict[str, Any]] | None = None
    purpose: str = "agent"
    reasoning_effort: str | None = "medium"
    max_tokens: int = 16000
    # agent
    task_id: str | None = None
    step_id: str | None = None
    agent: dict[str, Any] | None = None
    instruction: str | None = None
    context: str = ""
    settings: dict[str, Any] | None = None
    limits: dict[str, Any] = {}
    external_tools: list[dict[str, Any]] = []
    collaboration_note: str = ""
    max_iterations: int | None = None
    files: dict[str, str] = {}


class ToolResultIn(BaseModel):
    call_id: str
    result: str


@app.get("/healthz")
async def healthz():
    return {"ok": True}


@app.get("/readyz")
async def readyz():
    return {"ready": True, "actor": ACTOR}


@app.get("/status")
async def status():
    return {"actor": ACTOR, "role": ROLE, "jobs": {j.id: j.status for j in JOBS.values() if j.status in ("running", "waiting")}}


@app.post("/jobs", status_code=202)
async def create_job(body: JobIn):
    if body.id in JOBS:
        return {"id": body.id, "status": JOBS[body.id].status}
    job = Job(body.id, body.kind)
    JOBS[body.id] = job
    job.task = asyncio.create_task(_run(job, body))
    return {"id": job.id, "status": job.status}


@app.get("/jobs/{job_id}")
async def get_job(job_id: str, after: int = 0):
    job = JOBS.get(job_id)
    if job is None:
        raise HTTPException(404, "unknown job")
    return {"id": job.id, "status": job.status, "events": job.events[after:], "result": job.result, "error": job.error}


@app.post("/jobs/{job_id}/tool_results")
async def tool_result(job_id: str, body: ToolResultIn):
    job = JOBS.get(job_id)
    fut = job.pending.get(body.call_id) if job else None
    if fut is None or fut.done():
        raise HTTPException(409, "no such pending tool call")
    fut.set_result(body.result)
    return {"ok": True}


@app.post("/jobs/{job_id}/cancel")
async def cancel(job_id: str):
    job = JOBS.get(job_id)
    if job and job.task and not job.task.done():
        job.task.cancel()
    return {"ok": True}


async def _run(job: Job, body: JobIn) -> None:
    try:
        if body.kind == "llm":
            resp = await gateway.complete(model=body.model, messages=body.messages or [], purpose=body.purpose,
                                          reasoning_effort=body.reasoning_effort, max_tokens=body.max_tokens)  # fmt: skip
            job.result = {"content": resp.content, "usage": resp.usage.__dict__}
        elif body.kind == "agent":
            job.result = await _run_agent(job, body)
        else:
            raise ValueError(f"unknown job kind {body.kind!r}")
        job.status = "done"
    except asyncio.CancelledError:
        job.status, job.error = "cancelled", "cancelled by the coordinator"
    except GuardrailExceeded as e:
        job.status, job.error = "failed", f"guardrail[{e.kind}]: {e}"
    except LLMError as e:
        job.status, job.error = "failed", str(e)
    except Exception as e:  # report anything to the coordinator rather than dying silently
        job.status, job.error = "failed", f"{type(e).__name__}: {e}"[:1000]
    finally:
        _forget_old_jobs()


async def _run_agent(job: Job, body: JobIn) -> dict[str, Any]:
    settings = RuntimeSettings(**(body.settings or {}))
    run = ActorRun(job, body.task_id or "task", settings, body.limits)
    before = _write_files(run.workspace, body.files)
    agent = _resolve(body.agent or {})
    ctx = StepContext(step_id=body.step_id or "step", context=body.context, collaboration_note=body.collaboration_note)
    if body.max_iterations:
        ctx.max_iterations = body.max_iterations
    ctx.extra_tools = {t["name"]: ExtraTool(t, _external(job, t["name"])) for t in body.external_tools}
    result = await run_agent(run, agent, body.instruction or "", ctx)
    return {
        "output": result.output,
        "success": result.success,
        "error": result.error,
        "tool_calls": result.tool_calls,
        "files": _changed_files(run.workspace, before),
    }


def _external(job: Job, name: str):
    """A tool the coordinator carries out (it talks to other agents): wait here for its answer."""

    async def call(args: dict[str, Any]) -> str:
        call_id = f"ext_{uuid.uuid4().hex[:10]}"
        fut = asyncio.get_running_loop().create_future()
        job.pending[call_id] = fut
        job.status = "waiting"
        job.emit("external_call", call_id=call_id, tool=name, args=args)
        try:
            return await fut
        finally:
            job.pending.pop(call_id, None)
            job.status = "running"

    return call


def _resolve(a: dict[str, Any]) -> ResolvedAgent:
    head = Agent(id=a["id"], latest_version=a.get("version", 1), created_by="user")
    version = AgentVersion(agent_id=a["id"], version=a.get("version", 1), name=a["name"], role=a.get("role", ""),
                           system_prompt=a.get("system_prompt", ""), model=a.get("model"),
                           temperature=a.get("temperature"), skill_refs=[], tags=[], runtime="local")  # fmt: skip
    skills = [SkillVersion(skill_id=s["skill_id"], version=s.get("version", 1), name=s["name"],
                           description=s.get("description", ""), tags=s.get("tags", []),
                           instructions=s.get("instructions", ""), tool=s.get("tool"), tool_impl=s.get("tool_impl"))
              for s in a.get("skills", [])]  # fmt: skip
    return ResolvedAgent(head=head, version=version, skills=skills)


def _write_files(root: Path, files: dict[str, str]) -> dict[str, float]:
    for rel, content in files.items():
        p = (root / rel).resolve()
        if p.is_relative_to(root.resolve()):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content)
    return {str(p.relative_to(root)): p.stat().st_mtime for p in root.rglob("*") if p.is_file()}


def _changed_files(root: Path, before: dict[str, float]) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in root.rglob("*"):
        if not p.is_file() or p.name.startswith(".") or p.stat().st_size > MAX_FILE_BYTES:
            continue
        rel = str(p.relative_to(root))
        if before.get(rel) != p.stat().st_mtime:
            try:
                out[rel] = p.read_text()
            except UnicodeDecodeError:
                continue
    return out


def _forget_old_jobs(keep_seconds: float = 3600) -> None:
    now = time.time()
    for jid in [j.id for j in JOBS.values() if j.status not in ("running", "waiting") and now - j.started > keep_seconds]:
        JOBS.pop(jid, None)


config.data_dir.mkdir(parents=True, exist_ok=True)
