from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Agent, AgentVersion, Skill, SkillVersion, new_id
from app.schemas import SkillIn, SkillOut
from app.services.errors import Conflict, NotFound, Invalid
from app.skills.builtin import TOOL_IMPLS


def _publish(skill_id: str) -> None:
    """Mirror the change to the LiteLLM Proxy's skill store in the background (no-op when not configured)."""
    from app.services.proxy_sync import proxy_sync

    proxy_sync.schedule(proxy_sync.sync_skill(skill_id))


def _validate(data: SkillIn) -> None:
    if data.tool_impl is not None and data.tool_impl not in TOOL_IMPLS:
        raise Invalid(f"unknown tool_impl {data.tool_impl!r}; available: {sorted(TOOL_IMPLS)}")
    if data.tool is not None and data.tool_impl is None:
        raise Invalid("a skill with a tool definition needs a tool_impl (see GET /api/tool-impls)")
    if data.tool_impl is not None and data.tool is None:
        raise Invalid("tool_impl given without a tool definition")


async def get_head(session: AsyncSession, skill_id: str) -> Skill:
    head = await session.get(Skill, skill_id)
    if head is None or head.deleted:
        raise NotFound(f"skill {skill_id} not found")
    return head


async def get_version(session: AsyncSession, skill_id: str, version: int | None = None) -> tuple[Skill, SkillVersion]:
    head = await get_head(session, skill_id)
    ver = await session.get(SkillVersion, (skill_id, version or head.latest_version))
    if ver is None:
        raise NotFound(f"skill {skill_id} v{version} not found")
    return head, ver


def to_out(head: Skill, ver: SkillVersion, used_by: int = 0) -> SkillOut:
    return SkillOut(
        id=head.id,
        version=ver.version,
        latest_version=head.latest_version,
        name=ver.name,
        description=ver.description,
        tags=ver.tags or [],
        instructions=ver.instructions,
        tool=ver.tool,
        tool_impl=ver.tool_impl,
        input_schema=ver.input_schema,
        output_schema=ver.output_schema,
        change_note=ver.change_note,
        used_by=used_by,
        created_at=head.created_at,
        updated_at=head.updated_at,
    )


async def _usage_counts(session: AsyncSession) -> dict[str, list[tuple[str, str, int]]]:
    """skill_id -> [(agent_id, agent_name, pinned_version)] over the latest version of live agents."""
    rows = await session.execute(
        select(Agent, AgentVersion)
        .join(AgentVersion, (AgentVersion.agent_id == Agent.id) & (AgentVersion.version == Agent.latest_version))
        .where(Agent.deleted.is_(False))
    )
    usage: dict[str, list[tuple[str, str, int]]] = {}
    for agent, av in rows:
        for ref in av.skill_refs or []:
            usage.setdefault(ref["skill_id"], []).append((agent.id, av.name, ref["version"]))
    return usage


async def list_skills(session: AsyncSession, q: str | None = None, tag: str | None = None) -> list[SkillOut]:
    rows = await session.execute(
        select(Skill, SkillVersion)
        .join(SkillVersion, (SkillVersion.skill_id == Skill.id) & (SkillVersion.version == Skill.latest_version))
        .where(Skill.deleted.is_(False))
        .order_by(SkillVersion.name)
    )
    usage = await _usage_counts(session)
    out = []
    for head, ver in rows:
        if tag and tag not in (ver.tags or []):
            continue
        if q and q.lower() not in f"{ver.name} {ver.description} {' '.join(ver.tags or [])} {head.id}".lower():
            continue
        out.append(to_out(head, ver, len(usage.get(head.id, []))))
    return out


async def get_skill(session: AsyncSession, skill_id: str, version: int | None = None) -> SkillOut:
    head, ver = await get_version(session, skill_id, version)
    usage = await _usage_counts(session)
    return to_out(head, ver, len(usage.get(skill_id, [])))


def _version_from(data: SkillIn, skill_id: str, version: int) -> SkillVersion:
    return SkillVersion(
        skill_id=skill_id,
        version=version,
        name=data.name,
        description=data.description,
        tags=data.tags,
        instructions=data.instructions,
        tool=data.tool.model_dump() if data.tool else None,
        tool_impl=data.tool_impl,
        input_schema=data.input_schema,
        output_schema=data.output_schema,
        change_note=data.change_note or ("Initial version" if version == 1 else ""),
    )


async def create_skill(session: AsyncSession, data: SkillIn) -> SkillOut:
    _validate(data)
    skill_id = data.id or new_id("skl")
    existing = await session.get(Skill, skill_id)
    if existing is not None:
        raise Conflict(f"skill id {skill_id} already exists")
    head = Skill(id=skill_id, latest_version=1)
    session.add(head)
    await session.flush()
    ver = _version_from(data, skill_id, 1)
    session.add(ver)
    await session.commit()
    _publish(skill_id)
    return to_out(head, ver)


async def update_skill(session: AsyncSession, skill_id: str, data: SkillIn) -> SkillOut:
    """Editing never mutates: it adds version N+1. Agents keep their pinned version until they are updated."""
    _validate(data)
    head = await get_head(session, skill_id)
    head.latest_version += 1
    ver = _version_from(data, skill_id, head.latest_version)
    session.add(ver)
    await session.commit()
    _publish(skill_id)
    return await get_skill(session, skill_id)


async def delete_skill(session: AsyncSession, skill_id: str) -> None:
    head = await get_head(session, skill_id)
    head.deleted = True
    await session.commit()
    _publish(skill_id)


async def list_versions(session: AsyncSession, skill_id: str) -> list[SkillOut]:
    head = await get_head(session, skill_id)
    rows = await session.scalars(
        select(SkillVersion).where(SkillVersion.skill_id == skill_id).order_by(SkillVersion.version.desc())
    )
    return [to_out(head, v) for v in rows]


async def agents_using(session: AsyncSession, skill_id: str) -> list[dict]:
    await get_head(session, skill_id)
    usage = await _usage_counts(session)
    return [{"agent_id": a, "name": n, "skill_version": v} for a, n, v in usage.get(skill_id, [])]
