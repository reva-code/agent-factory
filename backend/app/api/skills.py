from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.schemas import SkillIn, SkillOut
from app.services import skills as svc
from app.skills.builtin import STARTER_SKILLS, TOOL_IMPLS

router = APIRouter(prefix="/api", tags=["skills"])


@router.get("/skills", response_model=list[SkillOut])
async def list_skills(q: str | None = None, tag: str | None = None, session: AsyncSession = Depends(get_session)):
    return await svc.list_skills(session, q, tag)


@router.post("/skills", response_model=SkillOut, status_code=201)
async def create_skill(data: SkillIn, session: AsyncSession = Depends(get_session)):
    return await svc.create_skill(session, data)


@router.get("/skills/{skill_id}", response_model=SkillOut)
async def get_skill(skill_id: str, version: int | None = None, session: AsyncSession = Depends(get_session)):
    return await svc.get_skill(session, skill_id, version)


@router.put("/skills/{skill_id}", response_model=SkillOut)
async def update_skill(skill_id: str, data: SkillIn, session: AsyncSession = Depends(get_session)):
    return await svc.update_skill(session, skill_id, data)


@router.delete("/skills/{skill_id}", status_code=204)
async def delete_skill(skill_id: str, session: AsyncSession = Depends(get_session)):
    await svc.delete_skill(session, skill_id)
    return Response(status_code=204)


@router.get("/skills/{skill_id}/versions", response_model=list[SkillOut])
async def skill_versions(skill_id: str, session: AsyncSession = Depends(get_session)):
    return await svc.list_versions(session, skill_id)


@router.get("/skills/{skill_id}/agents")
async def skill_agents(skill_id: str, session: AsyncSession = Depends(get_session)):
    return await svc.agents_using(session, skill_id)


@router.get("/tool-impls")
async def tool_impls():
    """Built-in tool implementations a skill can bind to, with a default tool definition for each."""
    defaults = {s["tool_impl"]: s["tool"] for s in STARTER_SKILLS if s.get("tool_impl")}
    return [{"id": k, "default_tool": defaults.get(k), "doc": (fn.__doc__ or "").strip()} for k, fn in TOOL_IMPLS.items()]
