from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.guards import REGISTRY, check_text
from app.guards.base import GuardContext
from app.llm.gateway import get_gateway
from app.services.settings import get_settings

router = APIRouter(prefix="/api/guards", tags=["guards"])


class CheckIn(BaseModel):
    text: str = Field(min_length=1)
    stage: str = "input"


@router.get("")
async def list_guards(session: AsyncSession = Depends(get_session)):
    """Available guards with their current configuration and the model the LLM guards use."""
    s = await get_settings(session)
    model = GuardContext(settings=s, gateway=get_gateway(), stage="input").model
    return {
        "guard_model": model,
        "guards": [{"id": g.id, "name": g.name, "description": g.description, "kind": g.kind,
                    "config": s.guards[g.id].model_dump() if g.id in s.guards else None}
                   for g in REGISTRY.values()],  # fmt: skip
    }


@router.post("/check")
async def check(body: CheckIn, session: AsyncSession = Depends(get_session)):
    """Try the enabled guards on a piece of text without starting a task."""
    s = await get_settings(session)
    results = await check_text(body.text, body.stage, s, get_gateway())
    return {"blocked": any(r.verdict == "block" for r in results), "results": [r.to_dict() for r in results]}
