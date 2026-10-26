import os

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.llm import claude_code
from app.llm.embeddings import get_embedder
from app.schemas import RuntimeSettings
from app.services import settings as svc
from app.services.proxy_sync import proxy_sync

router = APIRouter(prefix="/api", tags=["settings"])


@router.get("/settings", response_model=RuntimeSettings)
async def get_settings(session: AsyncSession = Depends(get_session)):
    return await svc.get_settings(session)


@router.put("/settings", response_model=RuntimeSettings)
async def put_settings(data: RuntimeSettings, session: AsyncSession = Depends(get_session)):
    return await svc.update_settings(session, data)


@router.get("/models")
async def models(session: AsyncSession = Depends(get_session)):
    s = await svc.get_settings(session)
    return {
        "models": s.available_models,
        "default_model": s.default_model,
        "orchestrator_model": s.orchestrator_model,
        "providers": {"anthropic": bool(os.environ.get("ANTHROPIC_API_KEY")), "claude_code": claude_code.available()},
        "litellm_proxy": await proxy_sync.status(),
        "embedder": get_embedder().name,
    }


@router.get("/proxy")
async def proxy_status():
    """LiteLLM Proxy integration: whether model calls go through it, and what has been published to it."""
    return await proxy_sync.status()


@router.post("/proxy/sync")
async def proxy_resync():
    """Publish every skill and agent (and agent key) to the LiteLLM Proxy now (normally automatic)."""
    if not proxy_sync.enabled:
        return {**await proxy_sync.status(), "detail": "Set AF_LITELLM_PROXY_URL to enable the LiteLLM Proxy."}
    await proxy_sync.reconcile()
    return await proxy_sync.status()


@router.get("/ax/status")
async def ax_status(session: AsyncSession = Depends(get_session)):
    """AX runtime: whether it is on, whether the cluster answers, and which tokens are in place (never their values)."""
    from app.ax import secrets
    from app.ax.client import AXClient

    s = (await svc.get_settings(session)).ax
    return {
        "enabled": s.enabled,
        "cluster": await AXClient(s).health(),
        "secrets": secrets.status(s.secrets_dir),
        "repo": s.repo,
    }


@router.get("/ax/actors")
async def ax_actors(session: AsyncSession = Depends(get_session)):
    """AX mode: every agent's actor (and the Super Agent's) with what it is doing; used by the AX dashboard.
    Live state (RUNNING / SUSPENDED) and placement come from Agent Substrate, which the dashboard reads itself."""
    from app.ax.actors import SUPER_AGENT_ACTOR, actor_name, pool
    from app.services import agents as agent_svc

    s = (await svc.get_settings(session)).ax
    agents = await agent_svc.list_agents(session)
    rows = [{"actor": SUPER_AGENT_ACTOR, "agent_id": "super_agent", "label": "Super Agent", "role": "super_agent",
             "description": "Analyzes requests, picks or creates agents, plans and synthesizes."}]
    rows += [{"actor": actor_name(a.id), "agent_id": a.id, "label": a.name, "role": "agent", "description": a.role,
              "created_by": a.created_by} for a in agents if a.runtime == "local"]  # fmt: skip
    for r in rows:
        r["activity"] = pool.activity.get(r["actor"])
        r["created"] = r["actor"] in pool.known
    return {"ax_mode": bool(s.enabled and s.run_all_agents), "atespace": s.atespace,
            "app_url": "http://localhost:5173", "actors": rows}
