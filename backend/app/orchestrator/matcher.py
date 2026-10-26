"""Reuse-or-create: embedding retrieval + LLM re-rank over the Agent Repository."""

from dataclasses import dataclass, field
from typing import Any

from app import db
from app.models import new_id
from app.orchestrator import prompts
from app.orchestrator.schemas import AgentDesign, Rerank, Subtask
from app.runtime.context import TaskRun
from app.schemas import AgentIn, AgentOut, SkillRef
from app.services import agents as agent_svc
from app.services import skills as skill_svc

TOP_K = 5


@dataclass
class Decision:
    subtask_id: str
    action: str  # reuse | create
    agent_id: str
    agent_name: str
    score: float | None
    threshold: float
    reasoning: str
    candidates: list[dict[str, Any]] = field(default_factory=list)
    design: dict[str, Any] | None = None  # for "create": the agent spec (saved after approval)

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def _describe(a: AgentOut) -> str:
    rate = f"{a.success_rate:.0%}" if a.success_rate is not None else "n/a"
    where = ("runs Claude Code in an isolated AX sandbox on a cloned copy of the team's git repository; delivers a "
             "reviewed branch" if a.runtime == "ax" else "runs in-process; no git repository")  # fmt: skip
    return (f"- agent_id: {a.id}\n  name: {a.name}\n  role: {a.role}\n  skills: {', '.join(s.skill_id for s in a.skills)}\n"
            f"  tags: {', '.join(a.tags)}\n  runtime: {where}\n  past runs: {a.usage_count} (success {rate})")  # fmt: skip


async def match_subtask(run: TaskRun, sub: Subtask, reserved: dict[str, AgentDesign]) -> Decision:
    """`reserved`: agents designed earlier in this task (not saved yet); they are candidates too."""
    s = run.settings
    query = f"{sub.description}\nCapabilities: {', '.join(sub.capabilities)}"
    async with db.SessionLocal() as session:
        found = await agent_svc.search(session, query, TOP_K)

    # Agents that run on AX can only be used while AX is turned on.
    candidates = [{"agent": a, "similarity": sim} for a, sim in found if a.runtime != "ax" or s.ax.enabled]
    ranked: list[dict[str, Any]] = []
    if candidates or reserved:
        text = "\n".join(_describe(c["agent"]) for c in candidates)
        text += "".join(
            f"\n- agent_id: {aid}\n  name: {d.name}\n  role: {d.role}\n  skills: {', '.join(d.skills)}\n"
            f"  tags: {', '.join(d.tags)}\n  past runs: 0 (designed earlier in this task)"
            for aid, d in reserved.items()
        )
        hint = {
            "capabilities": sub.capabilities,
            "candidates": [{"agent_id": c["agent"].id, "words": " ".join([c["agent"].name, c["agent"].role, *c["agent"].tags,
                                                                          *(k.skill_id for k in c["agent"].skills)])}
                           for c in candidates]
            + [{"agent_id": aid, "words": " ".join([d.name, d.role, *d.tags, *d.skills])} for aid, d in reserved.items()],
        }  # fmt: skip
        run.budget.take_turn()
        rr, usage = await run.gateway.complete_json(
            model=s.orchestrator_model,
            messages=[
                {"role": "system", "content": prompts.RERANK_SYSTEM},
                {"role": "user", "content": prompts.RERANK_USER.format(
                    subtask=sub.description, capabilities=", ".join(sub.capabilities), candidates=text)},
            ],  # fmt: skip
            schema=Rerank,
            purpose="rerank",
            reasoning_effort=s.reasoning_effort,
            mock_hint=hint,
        )
        await run.charge(usage)
        by_id = {r.agent_id: r for r in rr.ranking}
        sims = {c["agent"].id: c["similarity"] for c in candidates}
        names = {c["agent"].id: c["agent"].name for c in candidates} | {aid: d.name for aid, d in reserved.items()}
        for aid in names:
            r = by_id.get(aid)
            ranked.append({
                "agent_id": aid, "name": names[aid], "similarity": round(sims.get(aid, 0.0), 4),
                "score": round(r.score, 3) if r else 0.0, "reasoning": r.reasoning if r else "not scored",
            })  # fmt: skip
        ranked.sort(key=lambda c: -c["score"])

    best = ranked[0] if ranked else None
    if best and best["score"] >= s.match_threshold:
        return Decision(
            subtask_id=sub.id, action="reuse", agent_id=best["agent_id"], agent_name=best["name"], score=best["score"],
            threshold=s.match_threshold, candidates=ranked,
            reasoning=f"Reusing {best['name']} (score {best['score']:.2f} ≥ threshold {s.match_threshold:.2f}): {best['reasoning']}",
        )  # fmt: skip

    design = await design_agent(run, sub, ranked)
    agent_id = new_id("agt")
    reserved[agent_id] = design
    why = (f"Best existing match was {best['name']} at {best['score']:.2f} (< {s.match_threshold:.2f})" if best
           else "The Agent Repository is empty")  # fmt: skip
    return Decision(
        subtask_id=sub.id, action="create", agent_id=agent_id, agent_name=design.name,
        score=best["score"] if best else None, threshold=s.match_threshold, candidates=ranked,
        reasoning=f"{why}, so creating a new agent. {design.reasoning}", design=design.model_dump(),
    )  # fmt: skip


async def design_agent(run: TaskRun, sub: Subtask, rejected: list[dict[str, Any]]) -> AgentDesign:
    s = run.settings
    async with db.SessionLocal() as session:
        catalog = await skill_svc.list_skills(session)
    skills_txt = "\n".join(f"- {k.id}: {k.name} - {k.description}{' (tool)' if k.tool else ''}" for k in catalog)
    rejected_txt = "\n".join(f"- {c['name']} (score {c['score']:.2f}): {c['reasoning']}" for c in rejected[:3]) or "(none)"
    run.budget.take_turn()
    design, usage = await run.gateway.complete_json(
        model=s.orchestrator_model,
        messages=[
            {"role": "system", "content": prompts.DESIGN_SYSTEM.format(runtime_rule=(
                '"ax" when the work is making code changes in the team\'s git repository (the agent then runs Claude '
                'Code in an isolated AX sandbox on a clone of it and delivers a reviewed branch); otherwise "local".'
                if s.ax.enabled else '"local" (AX sandboxes are turned off).'))},
            {"role": "user", "content": prompts.DESIGN_USER.format(
                subtask=sub.description, capabilities=", ".join(sub.capabilities), skills=skills_txt,
                models=", ".join(s.available_models), rejected=rejected_txt,
                runtime_note=f"Team git repository (for runtime ax): {s.ax.repo}" if s.ax.enabled else "")},
        ],  # fmt: skip
        schema=AgentDesign,
        purpose="design_agent",
        reasoning_effort=s.reasoning_effort,
        mock_hint={"capabilities": sub.capabilities, "description": sub.description,
                   "skills": [{"id": k.id, "words": " ".join([k.name, k.description, *k.tags])} for k in catalog]},
    )  # fmt: skip
    await run.charge(usage)
    known = {k.id for k in catalog}
    design.skills = [k for k in dict.fromkeys(design.skills) if k in known]
    if design.model and design.model not in s.available_models:
        design.model = None
    design.tags = [t.lower() for t in design.tags][:10]
    if not s.ax.enabled:
        design.runtime = "local"
    return design


async def create_designed_agent(agent_id: str, design: dict[str, Any], task_id: str) -> AgentOut:
    d = AgentDesign(**design)
    async with db.SessionLocal() as session:
        return await agent_svc.create_agent(
            session,
            AgentIn(name=d.name, role=d.role, system_prompt=d.system_prompt, model=d.model,
                    skills=[SkillRef(skill_id=k) for k in d.skills], tags=d.tags, runtime=d.runtime,
                    runtime_config={"cpu": "1", "memory": "1Gi"} if d.runtime == "ax" else None,
                    change_note=f"Created by Super Agent for task {task_id}"),  # fmt: skip
            created_by="super_agent",
            agent_id=agent_id,
        )
