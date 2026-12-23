"""Idempotent seed: starter skills (created if missing) and starter agents (only into an empty agent repository)."""

import logging

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Agent, Skill
from app.schemas import AgentIn, SkillIn, SkillRef
from app.services import agents as agent_svc
from app.services import skills as skill_svc
from app.skills.builtin import STARTER_SKILLS

log = logging.getLogger(__name__)

STARTER_AGENTS = [
    {
        "id": "agt_researcher",
        "capability_classes": ["WebResearch"],
        "name": "Research Analyst",
        "role": "Researches topics on the web, gathers and cross-checks facts, and produces sourced findings.",
        "system_prompt": "Investigate the question thoroughly. Prefer primary and recent sources, cross-check key "
        "facts, and separate established facts from claims. Return structured findings with source URLs.",
        "skills": ["web_search", "summarize", "write_file"],
        "tags": ["research", "web", "facts", "sources"],
    },
    {
        "id": "agt_engineer",
        "capability_classes": ["Programming"],
        "name": "Software Engineer",
        "role": "Writes, runs and debugs code; builds small tools and scripts.",
        "system_prompt": "Write correct, readable code. Run it to verify behaviour before you answer. When something "
        "fails, read the error and fix it. Return the final code and how to use it.",
        "skills": ["write_code", "run_python", "read_file", "write_file"],
        "tags": ["coding", "python", "software", "debugging"],
    },
    {
        "id": "agt_data_analyst",
        "capability_classes": ["DataAnalysis", "DataGeneration"],
        "name": "Data Analyst",
        "role": "Analyses datasets (CSV), computes statistics and explains insights.",
        "system_prompt": "Profile the data first, then answer the question with exact numbers computed by tools. "
        "Explain what the numbers mean and note data quality issues.",
        "skills": ["data_analysis", "run_python", "read_file", "write_file"],
        "tags": ["data", "analysis", "statistics", "csv"],
    },
    {
        "id": "agt_writer",
        "capability_classes": ["TechnicalWriting", "BusinessWriting"],
        "name": "Technical Writer",
        "role": "Turns notes and findings into clear, well-structured reports and documentation.",
        "system_prompt": "Write for the stated audience. Use clear headings, short paragraphs and concrete examples. "
        "Do not invent facts beyond the material you were given; flag gaps instead.",
        "skills": ["summarize", "read_file", "write_file"],
        "tags": ["writing", "report", "documentation"],
    },
    {
        "id": "agt_reviewer",
        "capability_classes": ["ReviewWork"],
        "name": "Quality Reviewer",
        "role": "Reviews documents and code for accuracy, completeness and clarity, and gives actionable feedback.",
        "system_prompt": "Be rigorous and specific. Check the work against the original requirement. Every issue "
        "must come with a concrete fix. Finish with APPROVE or REVISE.",
        "skills": ["critique", "read_file"],
        "tags": ["review", "quality", "critique", "editing"],
    },
]


# Added to every repository, including existing ones (runs only when AX is turned on in Settings).
AX_AGENTS = [
    {
        "id": "agt_repo_engineer",
        "capability_classes": ["RepositoryChange"],
        "name": "Repo Engineer",
        "role": "Makes code changes in the team's git repository inside an isolated AX sandbox and delivers a "
        "reviewed branch.",
        "system_prompt": "Read the relevant code first. Make the smallest change that fully does what the task asks, "
        "following the repository's existing style. Run the code or its tests to check your change. Explain what "
        "you changed and why in a short summary.",
        "skills": ["write_code", "run_python", "read_file", "write_file"],
        "tags": ["repository", "git", "code change", "branch", "pull request", "tests", "python"],
        "runtime": "ax",
        "runtime_config": {"cpu": "1", "memory": "1Gi"},
    },
]


async def seed(session: AsyncSession) -> None:
    created_skills = 0
    for spec in STARTER_SKILLS:
        if await session.get(Skill, spec["id"]) is None:
            await skill_svc.create_skill(session, SkillIn(**spec))
            created_skills += 1
    n_agents = await session.scalar(select(func.count()).select_from(Agent))
    created_agents = 0
    if not n_agents:
        for spec in STARTER_AGENTS:
            data = AgentIn(
                name=spec["name"],
                role=spec["role"],
                system_prompt=spec["system_prompt"],
                skills=[SkillRef(skill_id=s) for s in spec["skills"]],
                tags=spec["tags"], capability_classes=spec.get("capability_classes", []),
            )
            await agent_svc.create_agent(session, data, created_by="user", agent_id=spec["id"])
            created_agents += 1
    for spec in AX_AGENTS:
        if await session.get(Agent, spec["id"]) is None:
            data = AgentIn(
                name=spec["name"], role=spec["role"], system_prompt=spec["system_prompt"],
                skills=[SkillRef(skill_id=s) for s in spec["skills"]], tags=spec["tags"],
                capability_classes=spec.get("capability_classes", []),
                runtime=spec["runtime"], runtime_config=spec["runtime_config"],
            )  # fmt: skip
            await agent_svc.create_agent(session, data, created_by="user", agent_id=spec["id"])
            created_agents += 1
    if created_skills or created_agents:
        log.info("seeded %d skills, %d agents", created_skills, created_agents)
