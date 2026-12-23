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


# ---------- ontology matching (settings.match_strategy == "ontology") ----------


class OntoSubtask(Subtask):
    capability_classes: list[str] = Field(
        default_factory=list, description="1-2 capability class names from the taxonomy that this subtask needs, most specific that fits")


class OntoAnalysis(Analysis):
    subtasks: list[OntoSubtask]


class NewCapability(BaseModel):
    name: str = Field(description="CamelCase class name, e.g. WineTasting")
    parent: str = Field(description="existing taxonomy class it is a narrower kind of")
    label: str
    comment: str = Field(description="one sentence: what this kind of work is")


class OntoAgentDesign(AgentDesign):
    capability_classes: list[str] = Field(default_factory=list, description="taxonomy classes this agent provides (may include new_capabilities names)")
    new_capabilities: list[NewCapability] = Field(
        default_factory=list, description="only when no taxonomy class describes the agent's work")
