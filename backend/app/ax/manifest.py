"""Turn an Agent Factory agent + step into an AX Task manifest (Claude Code in an Agent Substrate sandbox)."""

import base64
import io
import re
import tarfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from app.ax import secrets
from app.schemas import AXSettings
from app.services.agents import ResolvedAgent
from app.services.skill_packages import skill_md, skill_slug

RUN_SCRIPT = Path(__file__).with_name("agent-run.sh")
EGRESS_POLICY = Path(__file__).with_name("egress-policy.yaml")

# Claude Code tools each built-in tool implementation grants inside the sandbox.
TOOLS_BY_IMPL = {
    "read_file": ["Read", "Glob", "Grep"],
    "list_files": ["Glob"],
    "write_file": ["Write", "Edit"],
    "run_python": ["Bash(python3:*)", "Bash(pytest:*)"],
    "analyze_csv": ["Read", "Bash(python3:*)"],
    "web_search": [],  # sandboxes only reach GitHub and the Claude API
}
TOOLS_BY_SKILL = {"write_code": ["Read", "Edit", "Write", "Glob", "Grep"]}
BASE_TOOLS = ["Read", "Glob", "Grep", "Skill"]
DEFAULT_SIZE = {"cpu": "1", "memory": "1Gi"}


def ax_name(task_id: str, step_id: str, attempt: int = 1) -> str:
    """Lowercase RFC 1123 label, unique per task step (and retry)."""
    base = f"af-{task_id.split('_', 1)[-1]}-{re.sub(r'[^a-z0-9]+', '-', step_id.lower())}".strip("-")
    return (base if attempt == 1 else f"{base}-r{attempt}")[:63].rstrip("-")


def claude_model(model: str | None) -> str:
    """Claude Code inside the sandbox takes aliases; map app model names onto them."""
    m = (model or "").lower()
    for alias in ("opus", "sonnet", "haiku"):
        if alias in m:
            return alias
    return ""


def allowed_tools(agent: ResolvedAgent) -> str:
    tools = list(BASE_TOOLS)
    for s in agent.skills:
        tools += TOOLS_BY_SKILL.get(s.skill_id, []) + TOOLS_BY_IMPL.get(s.tool_impl or "", [])
    return ",".join(dict.fromkeys(tools))


def skills_bundle(agent: ResolvedAgent) -> str:
    """The agent's skills as SKILL.md files (tar.gz, base64), unpacked into Claude Code's skills folder."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for sv in agent.skills:
            view = SimpleNamespace(id=sv.skill_id, name=sv.name, description=sv.description, tags=sv.tags or [],
                                   instructions=sv.instructions, tool=sv.tool, tool_impl=sv.tool_impl, version=sv.version)
            data = skill_md(view).encode()
            info = tarfile.TarInfo(f"{skill_slug(sv.skill_id)}/SKILL.md")
            info.size, info.mode = len(data), 0o644
            tar.addfile(info, io.BytesIO(data))
    return base64.b64encode(buf.getvalue()).decode()


def role_instructions(agent: ResolvedAgent) -> str:
    v = agent.version
    parts = [f"You are {v.name}. {v.role}".strip(), v.system_prompt.strip(),
             "You are working in a git repository cloned for you. Make the change the task asks for, keep it focused, "
             "and check it with the tools you have. Do not commit or push; that happens after review."]  # fmt: skip
    return "\n\n".join(p for p in parts if p)


def build_task(*, name: str, agent: ResolvedAgent, task_id: str, step_id: str, prompt: str, branch: str,
               push: bool, settings: AXSettings, default_model: str) -> dict[str, Any]:  # fmt: skip
    claude_var, claude_token = secrets.claude_env(settings.secrets_dir)
    github = secrets.github_token(settings.secrets_dir)
    size = {**DEFAULT_SIZE, **(agent.version.runtime_config or {})}
    env = {
        "AF_TASK_ID": task_id,
        "AF_STEP_ID": step_id,
        "AGENT_NAME": agent.version.name,
        "TASK_PROMPT": prompt,
        "TASK_BRANCH": branch,
        "ROLE_INSTRUCTIONS": role_instructions(agent),
        "ALLOWED_TOOLS": allowed_tools(agent),
        "CLAUDE_MODEL": claude_model(agent.version.model or default_model),
        "PUSH": "1" if push else "0",
        "AI_REVIEW": "1" if settings.ai_review else "0",
        "AF_SKILLS_B64": skills_bundle(agent),
        "REPO_URL": f"https://x-access-token:{github}@{settings.repo}",
        claude_var: claude_token,
        "IS_SANDBOX": "1",
        # Only api.anthropic.com is reachable: skip telemetry and update checks.
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "DISABLE_TELEMETRY": "1",
        "DISABLE_ERROR_REPORTING": "1",
        "DISABLE_AUTOUPDATER": "1",
        # A request in flight during pause/suspend loses its connection; time out quickly so Claude Code retries.
        "API_TIMEOUT_MS": "120000",
    }
    return {
        "apiVersion": "ax.io/v1alpha1",
        "kind": "Task",
        "metadata": {"name": name, "atespace": settings.atespace},
        "spec": {
            "image": settings.image,
            "command": ["sh", "-c", RUN_SCRIPT.read_text()],
            "env": [{"name": k, "value": v} for k, v in env.items()],
            "resources": {"requests": {"cpu": "250m", "memory": size["memory"]},
                          "limits": {"cpu": size["cpu"], "memory": size["memory"]}},  # fmt: skip
            "debug": True,  # guest services, so review decisions can be delivered with `ax ssh`
        },
    }
