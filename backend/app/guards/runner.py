import asyncio
import logging

from app.guards.base import GuardContext, GuardResult
from app.guards.builtin import REGISTRY
from app.llm.gateway import LLMGateway
from app.runtime.bus import SUPER_AGENT, USER
from app.schemas import RuntimeSettings

log = logging.getLogger(__name__)


async def check_text(text: str, stage: str, settings: RuntimeSettings, gateway: LLMGateway,
                     on_usage=None) -> list[GuardResult]:  # fmt: skip
    """Run every enabled guard for `stage` in parallel."""
    ctx = GuardContext(settings=settings, gateway=gateway, stage=stage, on_usage=on_usage)
    active = [(REGISTRY[gid], cfg) for gid, cfg in settings.guards.items()
              if gid in REGISTRY and cfg.enabled and stage in cfg.stages]  # fmt: skip

    async def one(guard, cfg) -> GuardResult:
        try:
            flag = await guard.check(text, ctx)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            # Fail open: a broken guard (e.g. model unavailable) warns instead of blocking every task.
            log.warning("guard %s failed: %s", guard.id, e)
            return GuardResult(guard.id, guard.name, "error", f"Guard could not run: {e}"[:300])
        if not flag.flagged:
            return GuardResult(guard.id, guard.name, "pass", flag.reason, flag.details)
        return GuardResult(guard.id, guard.name, cfg.action, flag.reason, flag.details)

    return list(await asyncio.gather(*(one(g, c) for g, c in active)))


async def enforce(run, text: str, stage: str) -> list[GuardResult]:
    """Check `text` for a running task, record the outcome, and return the blocking results (empty = allowed)."""
    results = await check_text(text, stage, run.settings, run.gateway, on_usage=run.charge)
    if not results:
        return []
    await run.emit("guard_check", stage=stage, results=[r.to_dict() for r in results])
    what = "request" if stage == "input" else "final answer"
    blocked = [r for r in results if r.verdict == "block"]
    flagged = [r for r in results if r.verdict in ("warn", "error")]
    if blocked:
        lines = "\n".join(f"- {r.name}: {r.reason}" for r in blocked)
        await run.send(SUPER_AGENT, USER, "info", f"⛔ The {what} was blocked by a guard.\n{lines}", kind="guard", stage=stage)
    elif flagged:
        lines = "\n".join(f"- {r.name}: {r.reason}" for r in flagged)
        await run.send(SUPER_AGENT, USER, "info", f"⚠️ Guard warning on the {what}.\n{lines}", kind="guard", stage=stage)
    return blocked


def blocked_message(blocked: list[GuardResult], stage: str) -> str:
    what = "request" if stage == "input" else "final answer"
    return f"Blocked by {', '.join(r.name for r in blocked)} guard ({what}): " + " ".join(r.reason for r in blocked)
