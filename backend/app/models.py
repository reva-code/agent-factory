"""ORM models.

Skills and agents are versioned: a head row (`skills` / `agents`) holds identity and mutable stats, and every edit
inserts an immutable row in `skill_versions` / `agent_versions`. Agents pin skill versions in `skill_refs`.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, UTCDateTime, utcnow


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


class Skill(Base):
    __tablename__ = "skills"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    latest_version: Mapped[int] = mapped_column(Integer, default=1)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class SkillVersion(Base):
    __tablename__ = "skill_versions"

    skill_id: Mapped[str] = mapped_column(ForeignKey("skills.id"), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str] = mapped_column(Text, default="")
    tags: Mapped[list[str]] = mapped_column(JSON, default=list)
    instructions: Mapped[str] = mapped_column(Text, default="")
    # OpenAI-style function definition: {"name", "description", "parameters": JSON schema}
    tool: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # Key into app.skills.builtin.TOOL_IMPLS; None = instruction-only skill.
    tool_impl: Mapped[str | None] = mapped_column(String(64), nullable=True)
    input_schema: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    output_schema: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    change_note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Agent(Base):
    __tablename__ = "agents"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    latest_version: Mapped[int] = mapped_column(Integer, default=1)
    created_by: Mapped[str] = mapped_column(String(16), default="user")  # user | super_agent
    parent_id: Mapped[str | None] = mapped_column(String(64), nullable=True)  # set when cloned
    usage_count: Mapped[int] = mapped_column(Integer, default=0)
    success_count: Mapped[int] = mapped_column(Integer, default=0)
    failure_count: Mapped[int] = mapped_column(Integer, default=0)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class AgentVersion(Base):
    __tablename__ = "agent_versions"

    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id"), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    role: Mapped[str] = mapped_column(Text, default="")
    system_prompt: Mapped[str] = mapped_column(Text, default="")
    model: Mapped[str | None] = mapped_column(String(128), nullable=True)  # None = settings.default_model
    temperature: Mapped[float | None] = mapped_column(Float, nullable=True)
    skill_refs: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)  # [{"skill_id", "version"}]
    tags: Mapped[list[str]] = mapped_column(JSON, default=list)
    # Capability classes from the ontology (app/ontology/agent_factory.ttl) this agent provides, e.g. ["Translation"].
    capability_classes: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    capability_embedding: Mapped[list[float] | None] = mapped_column(JSON, nullable=True)
    change_note: Mapped[str] = mapped_column(Text, default="")
    # Where the agent runs: "local" (in this process) or "ax" (Claude Code in an AX/Agent Substrate sandbox).
    runtime: Mapped[str] = mapped_column(String(16), default="local")
    # Runtime options, e.g. {"cpu": "1", "memory": "1Gi"} for ax.
    runtime_config: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Task(Base):
    __tablename__ = "tasks"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    requirement: Mapped[str] = mapped_column(Text)
    # pending | analyzing | matching | awaiting_approval | planning | running | completed | failed | rejected | cancelled | blocked
    status: Mapped[str] = mapped_column(String(32), default="pending")
    require_approval: Mapped[bool] = mapped_column(Boolean, default=False)
    approval: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)  # {"kind", "payload"} while waiting
    analysis: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    plan: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    decisions: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    output: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    rerun_of: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Per-request options, e.g. {"ax_push": true}.
    options: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class TaskStep(Base):
    __tablename__ = "task_steps"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), index=True)
    step_id: Mapped[str] = mapped_column(String(64))
    agent_id: Mapped[str] = mapped_column(String(64))
    agent_version: Mapped[int] = mapped_column(Integer)
    instruction: Mapped[str] = mapped_column(Text)
    depends_on: Mapped[list[str]] = mapped_column(JSON, default=list)
    parent_step_id: Mapped[str | None] = mapped_column(String(64), nullable=True)  # set for delegated sub-steps
    depth: Mapped[int] = mapped_column(Integer, default=0)
    # pending | running | awaiting_review | completed | failed | skipped
    status: Mapped[str] = mapped_column(String(32), default="pending")
    # For steps run on AX: {"name", "state", "node", "phase", "diffstat", "verdict", "pushed", ...}
    ax: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    output: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class Message(Base):
    """Agent-to-agent (and super-agent) messages. Persisted and streamed to the UI."""

    __tablename__ = "messages"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    seq: Mapped[int] = mapped_column(Integer, index=True)  # per-task ordering
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), index=True)
    from_agent: Mapped[str] = mapped_column(String(64))
    to_agent: Mapped[str | None] = mapped_column(String(64), nullable=True)  # None = broadcast
    type: Mapped[str] = mapped_column(String(16))  # request | response | info | handoff
    content: Mapped[str] = mapped_column(Text)
    meta: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    timestamp: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class TaskEvent(Base):
    """Everything streamed to the Live Task View (status changes, decisions, messages, tool calls...), for replay."""

    __tablename__ = "task_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), index=True)
    type: Mapped[str] = mapped_column(String(32))
    data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    timestamp: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class ProxyLink(Base):
    """What the LiteLLM Proxy holds for a local object: a skill's proxy skill id, or an agent's virtual key."""

    __tablename__ = "proxy_links"

    kind: Mapped[str] = mapped_column(String(16), primary_key=True)  # "skill" | "agent_key"
    local_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    remote_id: Mapped[str] = mapped_column(String(128))  # proxy skill id, or the proxy agent id the key belongs to
    version: Mapped[int] = mapped_column(Integer, default=0)  # skill version published
    secret: Mapped[str | None] = mapped_column(Text, nullable=True)  # the agent's virtual key
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class SettingsRow(Base):
    __tablename__ = "settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
