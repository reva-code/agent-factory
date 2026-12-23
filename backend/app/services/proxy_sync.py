"""Keep the LiteLLM Proxy in step with the Agent Factory (active when AF_LITELLM_PROXY_URL is set).

- Skills  -> the proxy's skill store (`custom_llm_provider=litellm_proxy`), packaged in the Agent Skills format
             (a zip with SKILL.md). The proxy has no update endpoint, so a new skill version replaces the old entry.
          -> the proxy's Claude Code plugin marketplace (the Admin UI's Skills page / Skill Hub), one plugin per skill
             ("af-<skill>"), downloaded from this backend's HTTPS plugin server (app/plugin_server.py).
- Agents  -> the proxy's agent registry as A2A agent cards, matched by `agent_name` == agent id ("agt_…";
             agents added to the proxy by hand are left alone).
- Keys    -> one virtual key per agent, issued against its proxy agent. The proxy shows an agent as "Active" once it
             has a key, and the agent's model calls use it, so requests and spend are attributed to that agent.

Every create/update/delete schedules a sync in the background, and the backend reconciles everything on startup.
What the proxy holds for each object (skill id, key) is remembered in the `proxy_links` table.
"""

import asyncio
import json
import logging
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import select

from app import db
from app.config import config
from app.models import ProxyLink
from app.schemas import AgentOut, SkillOut
from app.services import agents as agent_svc
from app.services import skills as skill_svc
from app.services.errors import NotFound
from app.services.skill_packages import (
    PLUGIN_PREFIX,
    plugin_archive,
    plugin_name,
    plugin_version,
    sha256,
    skill_archive,
    skill_md,
    skill_slug,
)

log = logging.getLogger(__name__)
OURS = "agt_"
SKILL_PARAMS = {"beta": "true", "custom_llm_provider": "litellm_proxy"}


def build_card(agent: AgentOut, skills: dict[str, Any]) -> dict[str, Any]:
    """Proxy agent registration: the agent's A2A card, pointing at this backend's A2A endpoint, or, when agents are
    published to GitHub, at the agent's folder there (the proxy is then a catalog: it forwards A2A calls to the card's
    url, so calls through the proxy don't reach the agent)."""
    from app.api.a2a import agent_card
    from app.services.github_sync import github_sync

    return {"agent_name": agent.id, "agent_card_params": agent_card(agent, skills, url=github_sync.agent_url(agent))}


class ProxySync:
    def __init__(self):
        self.transport: httpx.AsyncBaseTransport | None = None  # tests inject a fake proxy here
        self.last_sync: datetime | None = None
        self.last_error: str | None = None
        self._tasks: set[asyncio.Task] = set()
        self._lock = asyncio.Lock()
        self._keys: dict[str, str] = {}  # agent id -> virtual key (cache of proxy_links)

    @property
    def enabled(self) -> bool:
        return bool(config.litellm_proxy_url)

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=config.litellm_proxy_url, transport=self.transport, timeout=20,
                                 headers={"Authorization": f"Bearer {config.litellm_proxy_key}"})  # fmt: skip

    # ---------- links ----------

    async def _links(self, kind: str) -> dict[str, ProxyLink]:
        async with db.SessionLocal() as s:
            return {r.local_id: r for r in await s.scalars(select(ProxyLink).where(ProxyLink.kind == kind))}

    async def _save_link(self, kind: str, local_id: str, remote_id: str, version: int = 0, secret: str | None = None):
        async with db.SessionLocal() as s:
            await s.merge(ProxyLink(kind=kind, local_id=local_id, remote_id=remote_id, version=version, secret=secret))
            await s.commit()
        if kind == "agent_key" and secret:
            self._keys[local_id] = secret

    async def _drop_link(self, kind: str, local_id: str) -> None:
        async with db.SessionLocal() as s:
            row = await s.get(ProxyLink, (kind, local_id))
            if row:
                await s.delete(row)
                await s.commit()
        if kind == "agent_key":
            self._keys.pop(local_id, None)

    async def agent_key(self, agent_id: str) -> str | None:
        """The agent's own virtual key for model calls (None until it has been issued)."""
        if not self.enabled:
            return None
        if agent_id not in self._keys:
            links = await self._links("agent_key")
            self._keys.update({k: v.secret for k, v in links.items() if v.secret})
        return self._keys.get(agent_id)

    async def hub_url(self, agent_id: str) -> str | None:
        """The agent's A2A address on the proxy (None until it has been published)."""
        if not self.enabled:
            return None
        link = (await self._links("agent_key")).get(agent_id)
        hub = (config.a2a_hub_url or config.litellm_proxy_url or "").rstrip("/")
        return f"{hub}/a2a/{link.remote_id}" if link else None

    # ---------- skills ----------

    async def _remote_skill_ids(self, c: httpx.AsyncClient) -> set[str]:
        r = await c.get("/v1/skills", params={**SKILL_PARAMS, "limit": 1000})
        r.raise_for_status()
        return {s["id"] for s in r.json().get("data", [])}

    async def _delete_skill(self, c: httpx.AsyncClient, remote_id: str) -> None:
        r = await c.delete(f"/v1/skills/{remote_id}", params=SKILL_PARAMS)
        if r.status_code not in (200, 404):
            r.raise_for_status()

    async def _push_skill(self, c: httpx.AsyncClient, skill: SkillOut, link: ProxyLink | None, remote: set[str]) -> None:
        if link and link.version == skill.latest_version and link.remote_id in remote:
            return  # already published at this version
        if link and link.remote_id in remote:
            await self._delete_skill(c, link.remote_id)
        r = await c.post(
            "/v1/skills",
            params=SKILL_PARAMS,
            data={
                "display_title": skill.name,
                "description": skill.description or skill.name,
                "instructions": skill_md(skill),
                "metadata": json.dumps({"af_skill_id": skill.id, "af_version": skill.latest_version}),
            },
            files={"files[]": (f"{skill_slug(skill.id)}.zip", skill_archive(skill), "application/zip")},
        )
        r.raise_for_status()
        await self._save_link("skill", skill.id, r.json()["id"], version=skill.latest_version)

    async def _sync_skills(self, c: httpx.AsyncClient, skill_ids: list[str] | None) -> None:
        links = await self._links("skill")
        remote = await self._remote_skill_ids(c)
        async with db.SessionLocal() as s:
            live = {k.id: k for k in await skill_svc.list_skills(s)}
        targets = list(live) if skill_ids is None else skill_ids
        for sid in targets:
            if sid in live:
                await self._push_skill(c, live[sid], links.get(sid), remote)
            elif sid in links:  # deleted here
                await self._delete_skill(c, links[sid].remote_id)
                await self._drop_link("skill", sid)
        if skill_ids is None:  # full reconcile: drop links for skills that no longer exist
            for sid, link in links.items():
                if sid not in live:
                    if link.remote_id in remote:
                        await self._delete_skill(c, link.remote_id)
                    await self._drop_link("skill", sid)

    # ---------- Claude Code plugins (the Admin UI's Skills page) ----------

    def _plugin_body(self, skill: SkillOut) -> dict[str, Any]:
        return {
            "source": {"source": "archive", "url": f"{config.plugin_base_url}/plugins/{skill.id}.zip",
                       "sha256": sha256(plugin_archive(skill))},
            "version": plugin_version(skill),
            "description": skill.description or skill.name,
            "author": {"name": "Agent Factory"},
            "homepage": f"{config.public_url}/api/skills/{skill.id}",
            "keywords": list(skill.tags),
            "category": "Agent Factory",
        }  # fmt: skip

    async def _remote_plugins(self, c: httpx.AsyncClient) -> set[str]:
        r = await c.get("/claude-code/plugins", params={"enabled_only": "false"})
        r.raise_for_status()
        return {p["name"] for p in r.json().get("plugins", []) if p["name"].startswith(PLUGIN_PREFIX)}

    async def _sync_plugins(self, c: httpx.AsyncClient, skill_ids: list[str] | None) -> None:
        from app import plugin_server

        if not plugin_server.available():
            return  # no HTTPS certificate: the marketplace can't point at a download
        links = await self._links("plugin")
        remote = await self._remote_plugins(c)
        async with db.SessionLocal() as s:
            live = {k.id: k for k in await skill_svc.list_skills(s)}
        targets = list(live) if skill_ids is None else skill_ids
        for sid in targets:
            name = plugin_name(sid)
            if sid in live:
                skill = live[sid]
                link = links.get(sid)
                if link and link.version == skill.latest_version and name in remote:
                    continue
                body = self._plugin_body(skill)
                if name in remote:
                    r = await c.put(f"/claude-code/plugins/{name}", json=body)
                else:
                    r = await c.post("/claude-code/plugins", json={"name": name, **body})
                r.raise_for_status()
                await self._save_link("plugin", sid, name, version=skill.latest_version)
            else:
                if name in remote:
                    (await c.delete(f"/claude-code/plugins/{name}")).raise_for_status()
                await self._drop_link("plugin", sid)
        if skill_ids is None:  # full reconcile: remove our plugins for skills that no longer exist
            live_names = {plugin_name(sid) for sid in live}
            for name in remote - live_names:
                (await c.delete(f"/claude-code/plugins/{name}")).raise_for_status()
            for sid in set(links) - set(live):
                await self._drop_link("plugin", sid)

    # ---------- agents and their keys ----------

    async def _remote_agents(self, c: httpx.AsyncClient) -> dict[str, str]:
        r = await c.get("/v1/agents")
        r.raise_for_status()
        return {a["agent_name"]: a["agent_id"] for a in r.json() if str(a.get("agent_name", "")).startswith(OURS)}

    async def _key_works(self, key: str) -> bool:
        async with httpx.AsyncClient(base_url=config.litellm_proxy_url, transport=self.transport, timeout=10) as k:
            r = await k.get("/v1/models", headers={"Authorization": f"Bearer {key}"})
        return r.status_code == 200

    async def _revoke(self, c: httpx.AsyncClient, key: str | None = None, alias: str | None = None) -> None:
        body = {"keys": [key]} if key else {"key_aliases": [alias]}
        r = await c.post("/key/delete", json=body)
        if r.status_code >= 500:
            r.raise_for_status()

    async def _ensure_key(self, c: httpx.AsyncClient, agent_id: str, proxy_agent_id: str, link: ProxyLink | None) -> None:
        if link and link.secret and link.remote_id == proxy_agent_id and await self._key_works(link.secret):
            self._keys[agent_id] = link.secret
            return
        if link and link.secret:
            await self._revoke(c, key=link.secret)
        alias = f"agent-factory/{agent_id}"
        body = {"agent_id": proxy_agent_id, "key_alias": alias, "metadata": {"af_agent_id": agent_id}}
        r = await c.post("/key/generate", json=body)
        if r.status_code == 400 and "alias" in r.text.lower():  # a key from an earlier setup still holds the alias
            await self._revoke(c, alias=alias)
            r = await c.post("/key/generate", json=body)
        r.raise_for_status()
        await self._save_link("agent_key", agent_id, proxy_agent_id, secret=r.json()["key"])

    async def _cards(self, agent_ids: list[str] | None) -> dict[str, dict[str, Any]]:
        async with db.SessionLocal() as s:
            skills = {k.id: k for k in await skill_svc.list_skills(s)}
            if agent_ids is None:
                agents = await agent_svc.list_agents(s)
            else:
                agents = []
                for aid in agent_ids:
                    try:
                        agents.append(await agent_svc.get_agent(s, aid))
                    except NotFound:
                        pass
        return {a.id: build_card(a, skills) for a in agents}

    async def _sync_agents(self, c: httpx.AsyncClient, agent_ids: list[str] | None) -> None:
        cards = await self._cards(agent_ids)
        remote = await self._remote_agents(c)
        keys = await self._links("agent_key")
        for aid, card in cards.items():
            if aid in remote:
                (await c.put(f"/v1/agents/{remote[aid]}", json=card)).raise_for_status()
                proxy_id = remote[aid]
            else:
                r = await c.post("/v1/agents", json=card)
                r.raise_for_status()
                proxy_id = r.json()["agent_id"]
            await self._ensure_key(c, aid, proxy_id, keys.get(aid))
        stale = [a for a in remote if a not in cards] if agent_ids is None else [a for a in agent_ids if a not in cards]
        for aid in stale:
            if aid in keys and keys[aid].secret:
                await self._revoke(c, key=keys[aid].secret)
            await self._drop_link("agent_key", aid)
            if aid in remote:
                (await c.delete(f"/v1/agents/{remote[aid]}")).raise_for_status()

    # ---------- entry points ----------

    async def sync_agent(self, agent_id: str) -> None:
        await self._run(lambda c: self._sync_agents(c, [agent_id]))

    async def sync_skill(self, skill_id: str) -> None:
        async def skill(c):
            await self._sync_skills(c, [skill_id])
            await self._sync_plugins(c, [skill_id])

        await self._run(skill)

    async def reconcile(self) -> None:
        async def everything(c):
            await self._sync_skills(c, None)
            await self._sync_plugins(c, None)
            await self._sync_agents(c, None)

        await self._run(everything)

    async def _run(self, fn) -> None:
        async with self._lock, self._client() as c:
            try:
                await fn(c)
                self.last_sync, self.last_error = datetime.now(UTC), None
            except asyncio.CancelledError:
                raise
            except Exception as e:  # record anything, so a failed sync is visible in Settings
                self.last_error = f"{type(e).__name__}: {e}"[:500]
                log.warning("LiteLLM proxy sync failed: %s", self.last_error)

    def schedule(self, coro) -> None:
        """Fire and forget: changes here never wait on (or fail because of) the proxy."""
        if not self.enabled:
            coro.close()
            return
        t = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    async def drain(self) -> None:
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def status(self) -> dict[str, Any]:
        from app import plugin_server

        links = {k: await self._links(k) for k in ("skill", "plugin", "agent_key")} if self.enabled else {}
        return {
            "enabled": self.enabled,
            "url": config.litellm_proxy_url,
            "last_sync": self.last_sync.isoformat() if self.last_sync else None,
            "last_error": self.last_error,
            "skills_published": len(links.get("skill", {})),
            "plugins_published": len(links.get("plugin", {})),
            "plugin_server": config.plugin_base_url if plugin_server.available() else None,
            "agent_keys": len(links.get("agent_key", {})),
        }


proxy_sync = ProxySync()
