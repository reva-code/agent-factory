"""Keep a GitHub repository in step with the agent repository (active when AF_AGENT_REPO is set, e.g. "owner/agent-hub").

Each agent is published as a Claude Code plugin, so anyone with access to the repo can use it without the Agent
Factory, in their own Claude Code:

    /plugin marketplace add owner/agent-hub
    /plugin install <agent>@agent-hub

Layout (the whole repo is generated; hand edits are overwritten on the next sync):

    .claude-plugin/marketplace.json             every agent, as a plugin
    plugins/<agent>/.claude-plugin/plugin.json
    plugins/<agent>/agents/<agent>.md           Claude Code subagent: role, model, tools, system prompt
    plugins/<agent>/skills/<skill>/SKILL.md     the agent's skills (Agent Skills format)
    plugins/<agent>/agent-card.json             A2A card; `url` is this folder (the same card the AI hub lists)
    README.md

Every agent create/update/delete schedules a sync in the background, and the backend syncs on startup. The repo is
kept as a local clone in <data_dir>/agent-repo and pushed with the GitHub CLI's login (`gh auth login`).
"""

import asyncio
import json
import logging
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app import db
from app.config import config
from app.schemas import AgentOut, SkillOut
from app.services import agents as agent_svc
from app.services import skills as skill_svc
from app.services.skill_packages import skill_md, skill_slug

log = logging.getLogger(__name__)

# Agent Factory tool implementations -> the Claude Code tools that do the same job.
CLAUDE_CODE_TOOLS = {
    "web_search": ["WebSearch", "WebFetch"],
    "run_python": ["Bash"],
    "read_file": ["Read", "Glob", "Grep"],
    "write_file": ["Write", "Edit"],
    "list_files": ["Glob"],
    "analyze_csv": ["Read", "Bash"],
}
GIT_AUTH = ["-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential"]


def agent_slug(agent: AgentOut) -> str:
    """Install name: the id for named agents ("agt_data_analyst" -> "data-analyst"); for generated ids
    ("agt_01ebbdeb5c") the name plus the id's first characters, since names need not be unique."""
    rest = agent.id.removeprefix("agt_")
    if re.fullmatch(r"[0-9a-f]{10}", rest):
        return f"{skill_slug(agent.name)[:50]}-{rest[:4]}"
    return skill_slug(rest)


def _model(agent: AgentOut) -> str:
    m = (agent.model or "").lower()
    return next((alias for alias in ("opus", "sonnet", "haiku") if alias in m), "inherit")


def subagent_md(agent: AgentOut, skills: list[SkillOut]) -> str:
    """Claude Code subagent file (agents/<name>.md)."""
    tools: list[str] = []
    for s in skills:
        for t in CLAUDE_CODE_TOOLS.get(s.tool_impl or "", []):
            if t not in tools:
                tools.append(t)
    front = [f"name: {agent_slug(agent)}", f"description: {json.dumps(agent.role or agent.name)}"]
    if tools:
        front.append(f"tools: {', '.join(tools)}")
    front.append(f"model: {_model(agent)}")
    parts = ["---\n" + "\n".join(front) + "\n---", agent.system_prompt.strip()]
    if skills:
        lines = [f"- **{s.name}** (`skills/{skill_slug(s.id)}/SKILL.md`): {s.description or s.name}" for s in skills]
        parts.append("## Skills\n\n" + "\n".join(lines))
    parts.append(f"_Agent Factory agent `{agent.id}`, version {agent.version}._")
    return "\n\n".join(parts) + "\n"


class GitHubSync:
    def __init__(self):
        self.remote: str | None = None  # tests point this at a local bare repository
        self.last_sync: datetime | None = None
        self.last_error: str | None = None
        self.last_commit: str | None = None
        self._tasks: set[asyncio.Task] = set()
        self._lock = asyncio.Lock()

    @property
    def enabled(self) -> bool:
        return bool(config.agent_repo)

    @property
    def dir(self) -> Path:
        return (config.data_dir / "agent-repo").resolve()

    def _remote(self) -> str:
        return self.remote or f"https://github.com/{config.agent_repo}.git"

    def agent_url(self, agent: AgentOut) -> str | None:
        """Where the agent's folder is on GitHub (None when not configured)."""
        if not self.enabled:
            return None
        return f"https://github.com/{config.agent_repo}/tree/{config.agent_repo_branch}/plugins/{agent_slug(agent)}"

    async def _git(self, *args: str, cwd: Path | None = None, check: bool = True) -> str:
        p = await asyncio.create_subprocess_exec(
            "git", *GIT_AUTH, *args, cwd=cwd or self.dir,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )  # fmt: skip
        out, err = await p.communicate()
        if check and p.returncode:
            raise RuntimeError(f"git {args[0]} failed: {err.decode(errors='replace').strip()[:300]}")
        return out.decode().strip()

    async def _checkout(self) -> None:
        """A clean local copy of the remote branch (the repo may still be empty)."""
        branch = config.agent_repo_branch
        if not (self.dir / ".git").exists():
            shutil.rmtree(self.dir, ignore_errors=True)
            self.dir.parent.mkdir(parents=True, exist_ok=True)
            await self._git("clone", "--quiet", self._remote(), str(self.dir), cwd=self.dir.parent)
        await self._git("remote", "set-url", "origin", self._remote())
        await self._git("fetch", "--quiet", "origin")
        if await self._git("ls-remote", "--heads", "origin", branch):
            await self._git("checkout", "--quiet", "-B", branch, f"origin/{branch}")
            await self._git("reset", "--quiet", "--hard", f"origin/{branch}")
        else:
            await self._git("checkout", "--quiet", "--orphan", branch, check=False)
        await self._git("clean", "--quiet", "-fdx")

    async def _load(self) -> list[tuple[AgentOut, list[SkillOut]]]:
        async with db.SessionLocal() as s:
            out = []
            for agent in await agent_svc.list_agents(s):
                skills = [await skill_svc.get_skill(s, r.skill_id, r.version) for r in agent.skills]
                out.append((agent, skills))
        return out

    def _render(self, agents: list[tuple[AgentOut, list[SkillOut]]]) -> None:
        from app.api.a2a import agent_card

        root = self.dir
        for path in (root / "plugins", root / ".claude-plugin"):
            shutil.rmtree(path, ignore_errors=True)

        def write(rel: str, text: str) -> None:
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text)

        def dump(obj: Any) -> str:
            return json.dumps(obj, indent=2, ensure_ascii=False) + "\n"

        entries = []
        for agent, skills in sorted(agents, key=lambda a: a[0].id):
            slug = agent_slug(agent)
            base = f"plugins/{slug}"
            manifest = {"name": slug, "version": f"{agent.version}.0.0", "description": agent.role or agent.name,
                        "author": {"name": "Agent Factory"}, "keywords": list(agent.tags)}  # fmt: skip
            write(f"{base}/.claude-plugin/plugin.json", dump(manifest))
            write(f"{base}/agents/{slug}.md", subagent_md(agent, skills))
            for s in skills:
                write(f"{base}/skills/{skill_slug(s.id)}/SKILL.md", skill_md(s))
            card = agent_card(agent, {s.id: s for s in skills}, url=self.agent_url(agent))
            write(f"{base}/agent-card.json", dump(card))
            entries.append({**manifest, "source": f"./{base}", "category": "Agent Factory"})
        name = config.agent_repo.rsplit("/", 1)[-1]
        write(".claude-plugin/marketplace.json", dump({"name": name, "owner": {"name": "Agent Factory"},
                                                             "metadata": {"description": "Agents from the Agent Factory, as Claude Code plugins."},
                                                             "plugins": entries}))
        write("README.md", self._readme(name, agents))

    def _readme(self, name: str, agents: list[tuple[AgentOut, list[SkillOut]]]) -> str:
        rows = "\n".join(
            f"| [{a.name}](plugins/{agent_slug(a)}) | `{agent_slug(a)}` | {(a.role or '').replace('|', '/')} "
            f"| {', '.join(s.name for s in sk) or '—'} |"
            for a, sk in sorted(agents, key=lambda a: a[0].name.lower())
        )
        return f"""# {name}

Agents from the Agent Factory, published as Claude Code plugins. Use them in your own Claude Code; you don't need
the Agent Factory.

```
/plugin marketplace add {config.agent_repo}
/plugin install <agent>@{name}
```

Then ask Claude Code to use the agent (for example "use the {agent_slug(agents[0][0]) if agents else 'agent'} agent to ...").
Each folder also has the agent's A2A `agent-card.json`, as listed in the AI hub.

| Agent | Install name | What it does | Skills |
|---|---|---|---|
{rows}

_This repository is generated by the Agent Factory and updated automatically; edits here are overwritten._
"""

    async def _sync(self, reason: str) -> None:
        agents = await self._load()
        await self._checkout()
        self._render(agents)
        await self._git("add", "-A")
        if not await self._git("status", "--porcelain"):
            return  # nothing changed
        await self._git("commit", "--quiet", "-m", reason)
        await self._git("push", "--quiet", "origin", f"HEAD:{config.agent_repo_branch}")
        self.last_commit = await self._git("rev-parse", "--short", "HEAD")

    async def sync(self, reason: str = "Sync agents from the Agent Factory") -> None:
        async with self._lock:
            try:
                await self._sync(reason)
                self.last_sync, self.last_error = datetime.now(UTC), None
            except asyncio.CancelledError:
                raise
            except Exception as e:  # record anything, so a failed sync is visible in Settings
                self.last_error = f"{type(e).__name__}: {e}"[:500]
                log.warning("GitHub agent repo sync failed: %s", self.last_error)

    def schedule(self, coro) -> None:
        """Fire and forget: changes here never wait on (or fail because of) GitHub."""
        if not self.enabled:
            coro.close()
            return
        t = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    async def drain(self) -> None:
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "repo": f"https://github.com/{config.agent_repo}" if self.enabled else None,
            "last_sync": self.last_sync.isoformat() if self.last_sync else None,
            "last_commit": self.last_commit,
            "last_error": self.last_error,
        }


github_sync = GitHubSync()
