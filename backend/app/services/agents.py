from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.llm.embeddings import cosine, get_embedder
from app.models import Agent, AgentVersion, Skill, SkillVersion, new_id
from app.schemas import AgentIn, AgentOut, AgentSkillOut, AgentVersionOut, SkillRef
from app.services.errors import Invalid, NotFound


@dataclass
class ResolvedAgent:
    """An agent version with its pinned skill versions loaded: what the runtime executes."""

    head: Agent
    version: AgentVersion
    skills: list[SkillVersion]

    @property
    def id(self) -> str:
        return self.head.id

    @property
    def name(self) -> str:
        return self.version.name


async def _resolve_refs(session: AsyncSession, refs: list[SkillRef]) -> list[dict]:
    out, seen = [], set()
    for ref in refs:
        if ref.skill_id in seen:
            continue
        head = await session.get(Skill, ref.skill_id)
        if head is None or head.deleted:
            raise Invalid(f"unknown skill {ref.skill_id}")
        version = ref.version or head.latest_version
        if await session.get(SkillVersion, (ref.skill_id, version)) is None:
            raise Invalid(f"skill {ref.skill_id} has no version {version}")
        out.append({"skill_id": ref.skill_id, "version": version})
        seen.add(ref.skill_id)
    return out


async def _skill_versions(session: AsyncSession, refs: list[dict]) -> list[SkillVersion]:
    vers = []
    for ref in refs:
        v = await session.get(SkillVersion, (ref["skill_id"], ref["version"]))
        if v is not None:
            vers.append(v)
    return vers


def capability_text(name: str, role: str, tags: list[str], skills: list[SkillVersion], runtime: str = "local") -> str:
    """The text that represents what an agent can do; embedded for matching."""
    skill_txt = "; ".join(f"{s.name}: {s.description}" for s in skills)
    where = " Works in an isolated AX sandbox on a cloned git repository and delivers a reviewed branch." if runtime == "ax" else ""
    return f"{name}. {role}.{where} Tags: {', '.join(tags)}. Skills: {skill_txt}"


async def _embed(session: AsyncSession, av: AgentVersion) -> None:
    skills = await _skill_versions(session, av.skill_refs or [])
    [vec] = await get_embedder().embed([capability_text(av.name, av.role, av.tags or [], skills, av.runtime or "local")])
    av.capability_embedding = vec


def _publish(agent_id: str) -> None:
    """Mirror the change to the LiteLLM Proxy's agent registry and the GitHub agent repo in the background
    (each a no-op when not configured)."""
    from app.services.github_sync import github_sync
    from app.services.proxy_sync import proxy_sync

    proxy_sync.schedule(proxy_sync.sync_agent(agent_id))
    github_sync.schedule(github_sync.sync(f"Update {agent_id}"))


async def _to_out(session: AsyncSession, head: Agent, av: AgentVersion) -> AgentOut:
    skills = []
    for ref in av.skill_refs or []:
        sv = await session.get(SkillVersion, (ref["skill_id"], ref["version"]))
        sh = await session.get(Skill, ref["skill_id"])
        skills.append(
            AgentSkillOut(
                skill_id=ref["skill_id"],
                version=ref["version"],
                name=sv.name if sv else ref["skill_id"],
                latest_version=sh.latest_version if sh else ref["version"],
            )
        )
    runs = head.success_count + head.failure_count
    return AgentOut(
        id=head.id,
        version=av.version,
        latest_version=head.latest_version,
        name=av.name,
        role=av.role,
        system_prompt=av.system_prompt,
        model=av.model,
        temperature=av.temperature,
        skills=skills,
        tags=av.tags or [],
        capability_classes=av.capability_classes or [],
        created_by=head.created_by,
        parent_id=head.parent_id,
        usage_count=head.usage_count,
        success_count=head.success_count,
        failure_count=head.failure_count,
        success_rate=(head.success_count / runs) if runs else None,
        change_note=av.change_note,
        runtime=av.runtime or "local",
        runtime_config=av.runtime_config,
        created_at=head.created_at,
        updated_at=head.updated_at,
    )


async def get_head(session: AsyncSession, agent_id: str) -> Agent:
    head = await session.get(Agent, agent_id)
    if head is None or head.deleted:
        raise NotFound(f"agent {agent_id} not found")
    return head


async def get_version_row(session: AsyncSession, agent_id: str, version: int | None = None) -> tuple[Agent, AgentVersion]:
    head = await get_head(session, agent_id)
    av = await session.get(AgentVersion, (agent_id, version or head.latest_version))
    if av is None:
        raise NotFound(f"agent {agent_id} v{version} not found")
    return head, av


async def get_agent(session: AsyncSession, agent_id: str, version: int | None = None) -> AgentOut:
    head, av = await get_version_row(session, agent_id, version)
    return await _to_out(session, head, av)


async def resolve(session: AsyncSession, agent_id: str, version: int | None = None) -> ResolvedAgent:
    head, av = await get_version_row(session, agent_id, version)
    return ResolvedAgent(head=head, version=av, skills=await _skill_versions(session, av.skill_refs or []))


async def _latest_rows(session: AsyncSession) -> list[tuple[Agent, AgentVersion]]:
    rows = await session.execute(
        select(Agent, AgentVersion)
        .join(AgentVersion, (AgentVersion.agent_id == Agent.id) & (AgentVersion.version == Agent.latest_version))
        .where(Agent.deleted.is_(False))
        .order_by(Agent.created_at)
    )
    return [tuple(r) for r in rows]


async def list_agents(
    session: AsyncSession, q: str | None = None, tag: str | None = None, created_by: str | None = None
) -> list[AgentOut]:
    out = []
    for head, av in await _latest_rows(session):
        if tag and tag not in (av.tags or []):
            continue
        if created_by and head.created_by != created_by:
            continue
        if q and q.lower() not in f"{av.name} {av.role} {' '.join(av.tags or [])}".lower():
            continue
        out.append(await _to_out(session, head, av))
    return out


async def create_agent(
    session: AsyncSession, data: AgentIn, created_by: str = "user", parent_id: str | None = None, agent_id: str | None = None
) -> AgentOut:
    refs = await _resolve_refs(session, data.skills)
    head = Agent(id=agent_id or new_id("agt"), latest_version=1, created_by=created_by, parent_id=parent_id)
    session.add(head)
    await session.flush()
    av = AgentVersion(
        agent_id=head.id,
        version=1,
        name=data.name,
        role=data.role,
        system_prompt=data.system_prompt,
        model=data.model,
        temperature=data.temperature,
        skill_refs=refs,
        tags=data.tags,
        capability_classes=data.capability_classes,
        change_note=data.change_note or "Initial version",
        runtime=data.runtime,
        runtime_config=data.runtime_config,
    )
    await _embed(session, av)
    session.add(av)
    await session.commit()
    _publish(head.id)
    return await _to_out(session, head, av)


async def update_agent(session: AsyncSession, agent_id: str, data: AgentIn) -> AgentOut:
    head = await get_head(session, agent_id)
    refs = await _resolve_refs(session, data.skills)
    head.latest_version += 1
    av = AgentVersion(
        agent_id=agent_id,
        version=head.latest_version,
        name=data.name,
        role=data.role,
        system_prompt=data.system_prompt,
        model=data.model,
        temperature=data.temperature,
        skill_refs=refs,
        tags=data.tags,
        capability_classes=data.capability_classes,
        change_note=data.change_note,
        runtime=data.runtime,
        runtime_config=data.runtime_config,
    )
    await _embed(session, av)
    session.add(av)
    await session.commit()
    _publish(agent_id)
    return await _to_out(session, head, av)


async def delete_agent(session: AsyncSession, agent_id: str) -> None:
    head = await get_head(session, agent_id)
    head.deleted = True
    await session.commit()
    _publish(agent_id)


async def clone_agent(session: AsyncSession, agent_id: str, name: str | None = None) -> AgentOut:
    _, av = await get_version_row(session, agent_id)
    data = AgentIn(
        name=name or f"{av.name} (copy)",
        role=av.role,
        system_prompt=av.system_prompt,
        model=av.model,
        temperature=av.temperature,
        skills=[SkillRef(**r) for r in av.skill_refs or []],
        tags=av.tags or [],
        capability_classes=av.capability_classes or [],
        change_note=f"Cloned from {agent_id} v{av.version}",
        runtime=av.runtime or "local",
        runtime_config=av.runtime_config,
    )
    return await create_agent(session, data, created_by="user", parent_id=agent_id)


async def list_versions(session: AsyncSession, agent_id: str) -> list[AgentVersionOut]:
    await get_head(session, agent_id)
    rows = await session.scalars(
        select(AgentVersion).where(AgentVersion.agent_id == agent_id).order_by(AgentVersion.version.desc())
    )
    return [
        AgentVersionOut(
            version=v.version,
            name=v.name,
            role=v.role,
            model=v.model,
            runtime=v.runtime or "local",
            skills=[SkillRef(**r) for r in v.skill_refs or []],
            change_note=v.change_note,
            created_at=v.created_at,
        )
        for v in rows
    ]


async def search(session: AsyncSession, query: str, top_k: int = 5) -> list[tuple[AgentOut, float]]:
    """Embedding similarity only (the Super Agent adds an LLM re-rank on top)."""
    [qv] = await get_embedder().embed([query])
    scored = [(cosine(qv, av.capability_embedding or []), head, av) for head, av in await _latest_rows(session)]
    scored.sort(key=lambda t: -t[0])
    return [(await _to_out(session, h, av), s) for s, h, av in scored[:top_k]]


async def record_outcome(session: AsyncSession, agent_id: str, success: bool) -> None:
    head = await session.get(Agent, agent_id)
    if head is None:
        return
    head.usage_count += 1
    if success:
        head.success_count += 1
    else:
        head.failure_count += 1
    await session.commit()


async def ensure_embeddings(session: AsyncSession) -> int:
    """(Re)embed latest versions whose embedding is missing or from a different embedder (dimension mismatch)."""
    emb = get_embedder()
    rows = await _latest_rows(session)
    if not rows:
        return 0
    # Probe the real dimension (fastembed reports it after first use).
    await emb.embed(["probe"])
    n = 0
    for _, av in rows:
        if not av.capability_embedding or len(av.capability_embedding) != emb.dim:
            await _embed(session, av)
            n += 1
    if n:
        await session.commit()
    return n
