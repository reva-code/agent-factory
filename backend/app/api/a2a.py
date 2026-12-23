"""A2A (Agent2Agent, protocol 0.3) server: makes every agent in the repository callable by A2A clients,
including the LiteLLM Proxy (POST /a2a/<proxy agent id> on the proxy forwards here).

    GET  /a2a/{agent_id}/.well-known/agent-card.json   agent card
    POST /a2a/{agent_id}                               JSON-RPC 2.0: message/send, tasks/get, tasks/cancel

A message becomes a normal Agent Factory task that runs that one agent (content guards, history and the live task
view all apply). message/send waits for the result unless the caller sets configuration.blocking = false, in which
case it returns the task in state "working" and the caller polls tasks/get.
"""

import asyncio
import json
import uuid
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app import db
from app.config import config
from app.models import Task
from app.schemas import AgentOut
from app.services import agents as agent_svc
from app.services import skills as skill_svc
from app.services import tasks as task_svc
from app.services.errors import NotFound
from app.services.github_sync import github_sync
from app.services.proxy_sync import proxy_sync

router = APIRouter(prefix="/a2a", tags=["a2a"])

PROTOCOL_VERSION = "0.3.0"

# Agent Factory task status -> A2A TaskState
STATE = {
    "pending": "submitted",
    "analyzing": "working",
    "matching": "working",
    "planning": "working",
    "running": "working",
    "awaiting_approval": "input-required",
    "completed": "completed",
    "failed": "failed",
    "blocked": "rejected",
    "rejected": "rejected",
    "cancelled": "canceled",
}
FINAL = {"completed", "failed", "rejected", "canceled"}


def agent_card(agent: AgentOut, skills: dict[str, Any], url: str | None = None) -> dict[str, Any]:
    """`url`: where A2A clients should call the agent (default: this backend's endpoint)."""
    url = url or f"{config.public_url}/a2a/{agent.id}"
    return {
        "protocolVersion": PROTOCOL_VERSION,
        "name": agent.name,
        "description": agent.role or agent.name,
        "url": url,
        "preferredTransport": "JSONRPC",
        "version": str(agent.version),
        "capabilities": {"streaming": False, "pushNotifications": False},
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain"],
        "provider": {"organization": "Agent Factory", "url": config.public_url},
        # The agent's folder in the GitHub agent repo (usable without the Agent Factory), when configured.
        "documentationUrl": github_sync.agent_url(agent) or f"{config.public_url}/api/agents/{agent.id}",
        "skills": [
            {
                "id": s.skill_id,
                "name": s.name,
                "description": getattr(skills.get(s.skill_id), "description", "") or s.name,
                "tags": list(getattr(skills.get(s.skill_id), "tags", []) or []),
            }
            for s in agent.skills
        ],
    }


@router.get("/{agent_id}/.well-known/agent-card.json")
@router.get("/{agent_id}/.well-known/agent.json", include_in_schema=False)  # pre-0.3 clients
async def get_agent_card(agent_id: str):
    async with db.SessionLocal() as s:
        try:
            agent = await agent_svc.get_agent(s, agent_id)
        except NotFound:
            return JSONResponse({"detail": f"agent {agent_id} not found"}, status_code=404)
        skills = {k.id: k for k in await skill_svc.list_skills(s)}
    # Published to the AI hub (LiteLLM Proxy): send callers there, so calls go through its keys, spend and logs. Not
    # when agents are published to GitHub: the hub then lists the GitHub copy and can't forward calls.
    hub = None if github_sync.enabled else await proxy_sync.hub_url(agent_id)
    return agent_card(agent, skills, url=hub)


def _error(rid: Any, code: int, message: str) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}})


def _text_from_message(message: dict[str, Any]) -> str:
    """Text parts as-is; data parts as JSON. File parts are not supported and are named instead."""
    out = []
    for part in message.get("parts") or []:
        kind = part.get("kind") or ("text" if "text" in part else "data" if "data" in part else "file")
        if kind == "text":
            out.append(str(part.get("text", "")))
        elif kind == "data":
            out.append(json.dumps(part.get("data")))
        else:
            name = (part.get("file") or {}).get("name", "file")
            out.append(f"[attached file '{name}' was not included: file parts are not supported]")
    return "\n\n".join(p for p in out if p).strip()


def _agent_message(text: str, task_id: str, context_id: str) -> dict[str, Any]:
    return {"kind": "message", "messageId": f"msg-{uuid.uuid4().hex[:12]}", "role": "agent",
            "parts": [{"kind": "text", "text": text}], "taskId": task_id, "contextId": context_id}  # fmt: skip


async def _task_object(task_id: str, context_id: str | None = None) -> dict[str, Any] | None:
    async with db.SessionLocal() as s:
        task = await s.get(Task, task_id)
    if task is None:
        return None
    context_id = context_id or task_id
    state = STATE.get(task.status, "unknown")
    result: dict[str, Any] = {
        "kind": "task",
        "id": task.id,
        "contextId": context_id,
        "status": {"state": state, "timestamp": (task.finished_at or task.started_at or task.created_at).isoformat()},
        "history": [{"kind": "message", "messageId": f"in-{task.id}", "role": "user",
                     "parts": [{"kind": "text", "text": task.requirement}], "taskId": task.id, "contextId": context_id}],
        "metadata": {"agent_factory_task": f"{config.public_url}/api/tasks/{task.id}",
                     "tokens": task.tokens_in + task.tokens_out, "cost_usd": round(task.cost_usd, 6)},
    }  # fmt: skip
    if state == "completed" and task.output:
        result["artifacts"] = [{"artifactId": f"output-{task.id}", "name": "Final output",
                                "parts": [{"kind": "text", "text": task.output}]}]  # fmt: skip
        result["status"]["message"] = _agent_message(task.output, task.id, context_id)
    elif state in ("failed", "rejected", "canceled"):
        result["status"]["message"] = _agent_message(task.error or f"Task {task.status}.", task.id, context_id)
    return result


async def _wait(task_id: str) -> None:
    running = task_svc.manager._running.get(task_id)
    if running is not None:
        await asyncio.shield(running)


@router.post("/{agent_id}")
async def jsonrpc(agent_id: str, request: Request):
    try:
        body = await request.json()
    except ValueError:
        return _error(None, -32700, "Parse error: body is not JSON")
    rid = body.get("id")
    if body.get("jsonrpc") != "2.0" or not isinstance(body.get("method"), str):
        return _error(rid, -32600, "Invalid Request: expected JSON-RPC 2.0 with a method")
    method, params = body["method"], body.get("params") or {}

    if method in ("message/send", "SendMessage"):
        return await _message_send(agent_id, rid, params)
    if method in ("tasks/get", "GetTask"):
        task = await _task_object(str(params.get("id", "")))
        return _error(rid, -32001, "Task not found") if task is None else JSONResponse({"jsonrpc": "2.0", "id": rid, "result": task})
    if method in ("tasks/cancel", "CancelTask"):
        tid = str(params.get("id", ""))
        task_svc.manager.cancel(tid)
        await _wait(tid)
        task = await _task_object(tid)
        return _error(rid, -32001, "Task not found") if task is None else JSONResponse({"jsonrpc": "2.0", "id": rid, "result": task})
    if method in ("message/stream", "SendStreamingMessage"):
        return _error(rid, -32004, "Streaming is not supported by this agent; use message/send")
    return _error(rid, -32601, f"Method not found: {method}")


async def _message_send(agent_id: str, rid: Any, params: dict[str, Any]) -> JSONResponse:
    from app.orchestrator.direct import run_direct

    message = params.get("message") or {}
    text = _text_from_message(message)
    if not text:
        return _error(rid, -32602, "Invalid params: the message has no text")
    async with db.SessionLocal() as s:
        try:
            await agent_svc.get_head(s, agent_id)
        except NotFound:
            return _error(rid, -32001, f"Agent {agent_id} not found")
        task = await task_svc.create_task(s, text, require_approval=False)
    task_svc.manager.start(task.id, lambda: run_direct(task.id, agent_id))
    context_id = message.get("contextId") or task.id
    if (params.get("configuration") or {}).get("blocking", True):
        await _wait(task.id)
    return JSONResponse({"jsonrpc": "2.0", "id": rid, "result": await _task_object(task.id, context_id)})
