from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.schemas import AgentIn, AgentMatch, AgentOut, AgentSearchIn, AgentVersionOut, CloneIn
from app.services import agents as svc

router = APIRouter(prefix="/api/agents", tags=["agents"])


@router.get("", response_model=list[AgentOut])
async def list_agents(
    q: str | None = None,
    tag: str | None = None,
    created_by: str | None = None,
    session: AsyncSession = Depends(get_session),
):
    return await svc.list_agents(session, q, tag, created_by)


@router.post("", response_model=AgentOut, status_code=201)
async def create_agent(data: AgentIn, session: AsyncSession = Depends(get_session)):
    return await svc.create_agent(session, data)


@router.post("/search", response_model=list[AgentMatch])
async def search_agents(body: AgentSearchIn, session: AsyncSession = Depends(get_session)):
    return [AgentMatch(agent=a, similarity=round(s, 4)) for a, s in await svc.search(session, body.query, body.top_k)]


@router.get("/{agent_id}", response_model=AgentOut)
async def get_agent(agent_id: str, version: int | None = None, session: AsyncSession = Depends(get_session)):
    return await svc.get_agent(session, agent_id, version)


@router.put("/{agent_id}", response_model=AgentOut)
async def update_agent(agent_id: str, data: AgentIn, session: AsyncSession = Depends(get_session)):
    return await svc.update_agent(session, agent_id, data)


@router.delete("/{agent_id}", status_code=204)
async def delete_agent(agent_id: str, session: AsyncSession = Depends(get_session)):
    await svc.delete_agent(session, agent_id)
    return Response(status_code=204)


@router.post("/{agent_id}/clone", response_model=AgentOut, status_code=201)
async def clone_agent(agent_id: str, body: CloneIn | None = None, session: AsyncSession = Depends(get_session)):
    return await svc.clone_agent(session, agent_id, body.name if body else None)


@router.get("/{agent_id}/versions", response_model=list[AgentVersionOut])
async def agent_versions(agent_id: str, session: AsyncSession = Depends(get_session)):
    return await svc.list_versions(session, agent_id)
