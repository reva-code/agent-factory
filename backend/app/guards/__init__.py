"""Content guards: checks that run on a task's request (input) and final answer (output).

A guard either passes the text or flags it; Settings decides per guard whether a flag blocks the task or only warns.
To add a guard, subclass Guard (or LLMGuard for a model-based classifier) and add it to REGISTRY in builtin.py,
then give it a default in schemas.default_guards().
"""

from app.guards.base import Guard, GuardContext, GuardResult, LLMGuard
from app.guards.builtin import REGISTRY
from app.guards.runner import check_text, enforce

__all__ = ["Guard", "GuardContext", "GuardResult", "LLMGuard", "REGISTRY", "check_text", "enforce"]
