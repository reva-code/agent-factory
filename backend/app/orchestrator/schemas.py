"""Structured outputs the Super Agent asks the LLM for."""

from typing import Literal

from pydantic import BaseModel, Field


class Subtask(BaseModel):
    id: str = Field(description="short id like t1, t2")
    description: str
    capabilities: list[str]
    depends_on: list[str] = []


class Analysis(BaseModel):
    summary: str = Field(description="one-sentence restatement of the requirement")
    mode: Literal["single", "multi"]
    capabilities: list[str]
    subtasks: list[Subtask]
    reasoning: str = Field(description="why single vs multi, and why this decomposition")


class RerankItem(BaseModel):
    agent_id: str
    score: float = Field(ge=0, le=1)
    reasoning: str


class Rerank(BaseModel):
    ranking: list[RerankItem]


class AgentDesign(BaseModel):
    name: str
    role: str
    system_prompt: str
    skills: list[str]
    tags: list[str]
    model: str | None = None
    runtime: Literal["local", "ax"] = Field("local", description='"ax" only for code changes in the git repository')
    reasoning: str = Field(description="why a new agent was needed and why these skills")
