"""The capability ontology: class tree, what the reasoner infers about each agent, and an export for Protégé."""

from fastapi import APIRouter, Query
from fastapi.responses import Response

from app import db
from app.ontology import reasoner as onto
from app.services import agents as agent_svc
from app.services import skills as skill_svc

router = APIRouter(prefix="/api/ontology", tags=["ontology"])


async def _repo():
    async with db.SessionLocal() as s:
        agents = await agent_svc.list_agents(s)
        tools = {k.id for k in await skill_svc.list_skills(s) if k.tool}
    return agents, tools


@router.get("")
async def get_ontology():
    agents, tools = await _repo()
    try:
        r = await onto.ontology.reason(agents, tools)
    except Exception as e:  # noqa: BLE001  (Java missing or the reasoner crashed: still show the asserted tree)
        classes = onto.capability_classes()
        return {"classes": [c.__dict__ for c in classes.values()], "agents": [], "defined": {}, "consistent": None,
                "error": f"reasoner failed: {e}"[:500], "reasoner": None, "reasoner_ms": None}  # fmt: skip
    learned = _learned()
    return {
        "classes": [c.__dict__ | {"ancestors": sorted(r.ancestors.get(c.name, set())), "learned": c.name in learned}
                    for c in r.classes.values()],  # fmt: skip
        "agents": [{"agent_id": a.agent_id, "name": a.name, "direct": a.direct, "provides": sorted(a.provides),
                    "types": a.types, "unknown": a.unknown} for a in r.agents.values()],  # fmt: skip
        "defined": r.defined,
        "consistent": r.consistent,
        "error": r.error,
        "reasoner": r.reasoner,
        "reasoner_ms": r.ms,
    }


def _learned() -> set[str]:
    from rdflib import Graph
    from rdflib.namespace import OWL, RDF

    if not onto.learned_path().exists():
        return set()
    g = Graph()
    g.parse(onto.learned_path(), format="turtle")
    return {str(c)[len(str(onto.AF)):] for c in g.subjects(RDF.type, OWL.Class) if str(c).startswith(str(onto.AF))}


@router.get("/query")
async def who_provides(capability: list[str] = Query(...)):
    """Which agents can do work of these capability classes (the same shortlist the Super Agent uses)."""
    agents, tools = await _repo()
    r = await onto.ontology.reason(agents, tools)
    return {"required": capability, "unknown": [c for c in capability if c not in r.classes],
            "qualified": onto.qualified(r, capability)}  # fmt: skip


@router.get("/explain")
async def explain(capability: list[str] = Query(...)):
    """The reasoning behind a shortlist (see reasoner.explain), computed from the repository as it is now."""
    agents, tools = await _repo()
    return onto.explain(await onto.ontology.reason(agents, tools), capability)


@router.get("/export")
async def export(format: str = Query("turtle", pattern="^(turtle|rdfxml)$")):
    agents, tools = await _repo()
    text = onto.export(agents, tools, format)
    ext, media = ("owl", "application/rdf+xml") if format == "rdfxml" else ("ttl", "text/turtle")
    return Response(text, media_type=media,
                    headers={"Content-Disposition": f'attachment; filename="agent_factory.{ext}"'})  # fmt: skip
