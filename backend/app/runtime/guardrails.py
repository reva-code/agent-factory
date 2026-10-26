"""Per-task limits: turns, delegation depth, token and cost budget, wall-clock timeout, and loop detection."""

import hashlib
import json
import time
from collections import Counter
from dataclasses import dataclass, field

from app.llm.gateway import Usage
from app.schemas import RuntimeSettings


class GuardrailExceeded(Exception):
    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


@dataclass
class Budget:
    max_turns: int
    max_depth: int
    max_cost_usd: float
    max_tokens: int
    deadline: float  # time.monotonic()
    turns: int = 0
    usage: Usage = field(default_factory=Usage)
    _calls: Counter = field(default_factory=Counter)

    LOOP_LIMIT = 3  # identical tool call (same agent, tool, args) allowed this many times

    @classmethod
    def from_settings(cls, s: RuntimeSettings) -> "Budget":
        return cls(
            max_turns=s.max_turns,
            max_depth=s.max_depth,
            max_cost_usd=s.max_cost_usd,
            max_tokens=s.max_tokens,
            deadline=time.monotonic() + s.task_timeout_s,
        )

    def check(self) -> None:
        if time.monotonic() > self.deadline:
            raise GuardrailExceeded("timeout", "task timeout reached")
        if self.usage.cost_usd > self.max_cost_usd:
            raise GuardrailExceeded("budget", f"cost budget exceeded (${self.usage.cost_usd:.4f} > ${self.max_cost_usd})")
        if self.usage.tokens_in + self.usage.tokens_out > self.max_tokens:
            raise GuardrailExceeded("budget", f"token budget exceeded ({self.max_tokens})")

    def take_turn(self) -> None:
        self.check()
        if self.turns >= self.max_turns:
            raise GuardrailExceeded("turns", f"max turns per task reached ({self.max_turns})")
        self.turns += 1

    def charge(self, usage: Usage) -> None:
        self.usage.add(usage)

    def check_depth(self, depth: int) -> None:
        if depth > self.max_depth:
            raise GuardrailExceeded("depth", f"max delegation depth reached ({self.max_depth})")

    def check_tool_loop(self, agent_id: str, tool: str, args: dict) -> None:
        key = hashlib.sha1(f"{agent_id}|{tool}|{json.dumps(args, sort_keys=True, default=str)}".encode()).hexdigest()
        self._calls[key] += 1
        if self._calls[key] > self.LOOP_LIMIT:
            raise GuardrailExceeded("loop", f"loop detected: {tool} called {self._calls[key]} times with identical arguments")

    @property
    def remaining_seconds(self) -> float:
        return max(0.0, self.deadline - time.monotonic())


def check_delegation_cycle(chain: list[str], target: str) -> None:
    """chain = agent ids from the root step down to the caller. Delegating back into the chain is a cycle."""
    if target in chain:
        raise GuardrailExceeded("loop", f"delegation cycle: {' -> '.join(chain + [target])}")
