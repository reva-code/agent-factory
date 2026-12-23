from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

# ---------- settings ----------


class GuardConfig(BaseModel):
    enabled: bool = True
    action: Literal["block", "warn"] = "block"
    stages: list[Literal["input", "output"]] = ["input"]


def default_guards() -> dict[str, GuardConfig]:
    return {
        "abusive_language": GuardConfig(stages=["input", "output"]),
        "prompt_injection": GuardConfig(stages=["input"]),
        "pii": GuardConfig(action="warn", stages=["input"]),
        "blocked_terms": GuardConfig(stages=["input", "output"]),
    }


class AXSettings(BaseModel):
    """Google AX (on Agent Substrate) as an execution runtime for agents with runtime="ax"."""

    enabled: bool = False
    context: str = "kind-kind"  # kubectl context of the cluster running AX
    atespace: str = "default"
    ax_bin: str = "~/go/bin/ax"
    ate_bin: str = "~/go/bin/kubectl-ate"
    # Task image with Claude Code + git (the AX demo's ax-task-runner-claude).
    image: str = ("localhost:5001/ax-task-runner-claude@sha256:"
                  "38645b30a5b49a88c6c521c6858c2f607c8089502184e584b2dc9965a899415c")
    repo: str = "github.com/reva-code/tag-transition-target.git"  # what AX agents work on
    # Directory with `claude-token` (subscription token from `claude setup-token`) and `github-token`.
    secrets_dir: str = "~/.ax-demo-secrets"
    push_default: bool = True  # push the branch after approval (can be changed per request and at approval)
    ai_review: bool = True  # a read-only Claude pass reviews the diff before the human does
    suspend_while_waiting: bool = True  # free the sandbox's CPU/RAM while it waits for review
    keep_finished: bool = False  # keep the AX task/sandbox after the step ends (for debugging)

    # AX mode: the Super Agent and every agent run as long-lived AX actors, suspended when idle.
    run_all_agents: bool = False
    runtime_image: str = "localhost:5001/af-agent-runtime:latest"  # built by backend/scripts/build_actor_image.sh
    kubectl_bin: str = "kubectl"
    router_port: int = 8001  # local port for the atenet router port-forward
    idle_suspend_seconds: int = 30
    actor_cpu: str = "1"
    actor_memory: str = "1Gi"


class RuntimeSettings(BaseModel):
    default_model: str = "anthropic/claude-opus-5-5"
    orchestrator_model: str = "anthropic/claude-opus-5-5"
    available_models: list[str] = [
        "anthropic/claude-opus-5-5",
        "anthropic/claude-sonnet-5-5",
        "anthropic/claude-haiku-5-5",
        "anthropic/claude-fable-5-1",
        "claude-code/opus",
        "claude-code/sonnet",
        "claude-code/haiku",
        "mock/echo",
    ]
    # Passed to LiteLLM as reasoning_effort (maps to Anthropic output_config.effort): low | medium | high | xhigh | max
    reasoning_effort: str = "medium"
    match_threshold: float = Field(0.75, ge=0, le=1)
    # How candidate agents are found before the LLM re-rank: "embedding" (similarity search) or "ontology" (OWL
    # reasoner over capability classes; see app/ontology).
    match_strategy: Literal["embedding", "ontology"] = "embedding"
    max_turns: int = Field(40, ge=1, description="Max LLM turns across all agents in one task")
    max_depth: int = Field(3, ge=0, description="Max delegation depth (0 = no delegation)")
    max_cost_usd: float = Field(2.0, ge=0)
    max_tokens: int = Field(500_000, ge=1000, description="Token budget per task (in + out)")
    task_timeout_s: int = Field(900, ge=10)
    max_parallel: int = Field(4, ge=1)
    max_retries: int = Field(1, ge=0, description="Retries per failed step")
    require_approval_default: bool = False
    # Content guards (see app/guards). guard_model "" = the fast model of the default model's provider.
    guards: dict[str, GuardConfig] = Field(default_factory=default_guards)
    blocked_terms: list[str] = []
    guard_model: str = ""
    ax: AXSettings = Field(default_factory=AXSettings)


# ---------- skills ----------


class ToolDef(BaseModel):
    name: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    description: str
    parameters: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})


class SkillIn(BaseModel):
    id: str | None = Field(None, pattern=r"^[a-z0-9_\-]{2,64}$", description="Optional readable id")
    name: str
    description: str = ""
    tags: list[str] = []
    instructions: str = ""
    tool: ToolDef | None = None
    tool_impl: str | None = None
    input_schema: dict[str, Any] | None = None
    output_schema: dict[str, Any] | None = None
    change_note: str = ""


class SkillOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    version: int
    latest_version: int
    name: str
    description: str
    tags: list[str]
    instructions: str
    tool: dict[str, Any] | None
    tool_impl: str | None
    input_schema: dict[str, Any] | None
    output_schema: dict[str, Any] | None
    change_note: str
    used_by: int = 0
    created_at: datetime
    updated_at: datetime


# ---------- agents ----------


class SkillRef(BaseModel):
    skill_id: str
    version: int | None = None  # None = pin latest at save time


class AgentIn(BaseModel):
    name: str
    role: str = ""
    system_prompt: str = ""
    model: str | None = None
    temperature: float | None = Field(None, ge=0, le=2)
    skills: list[SkillRef] = []
    tags: list[str] = []
    capability_classes: list[str] = []  # ontology classes, e.g. ["Translation", "Localization"]
    change_note: str = ""
    runtime: Literal["local", "ax"] = "local"
    runtime_config: dict[str, Any] | None = None  # ax: {"cpu": "1", "memory": "1Gi"}


class AgentSkillOut(BaseModel):
    skill_id: str
    version: int
    name: str
    latest_version: int


class AgentOut(BaseModel):
    id: str
    version: int
    latest_version: int
    name: str
    role: str
    system_prompt: str
    model: str | None
    temperature: float | None
    skills: list[AgentSkillOut]
    tags: list[str]
    capability_classes: list[str] = []
    created_by: str
    parent_id: str | None
    usage_count: int
    success_count: int
    failure_count: int
    success_rate: float | None
    change_note: str
    runtime: str = "local"
    runtime_config: dict[str, Any] | None = None
    created_at: datetime
    updated_at: datetime


class AgentVersionOut(BaseModel):
    version: int
    name: str
    role: str
    model: str | None
    runtime: str = "local"
    skills: list[SkillRef]
    change_note: str
    created_at: datetime


class CloneIn(BaseModel):
    name: str | None = None


class AgentSearchIn(BaseModel):
    query: str
    top_k: int = 5


class AgentMatch(BaseModel):
    agent: AgentOut
    similarity: float


# ---------- tasks ----------


class TaskIn(BaseModel):
    requirement: str = Field(min_length=3)
    require_approval: bool | None = None
    ax_push: bool | None = None  # AX agents: push their branch after approval (None = Settings default)


class ApprovalIn(BaseModel):
    comment: str = ""


TaskStatus = Literal[
    "pending",
    "analyzing",
    "matching",
    "awaiting_approval",
    "planning",
    "running",
    "completed",
    "failed",
    "rejected",
    "cancelled",
    "blocked",
]


class TaskStepOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    step_id: str
    agent_id: str
    agent_version: int
    instruction: str
    depends_on: list[str]
    parent_step_id: str | None
    depth: int
    status: str
    ax: dict[str, Any] | None = None
    output: str | None
    error: str | None
    tokens_in: int
    tokens_out: int
    cost_usd: float
    started_at: datetime | None
    finished_at: datetime | None


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    seq: int
    task_id: str
    from_agent: str
    to_agent: str | None
    type: str
    content: str
    meta: dict[str, Any]
    timestamp: datetime


class TaskSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    requirement: str
    status: str
    tokens_in: int
    tokens_out: int
    cost_usd: float
    rerun_of: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    agent_ids: list[str] = []


class TaskOut(TaskSummary):
    require_approval: bool
    options: dict[str, Any] | None = None
    approval: dict[str, Any] | None
    analysis: dict[str, Any] | None
    plan: dict[str, Any] | None
    decisions: list[dict[str, Any]]
    output: str | None
    error: str | None
    steps: list[TaskStepOut] = []
    messages: list[MessageOut] = []
    agents: dict[str, dict[str, Any]] = {}  # id -> {name, created_by, version}
