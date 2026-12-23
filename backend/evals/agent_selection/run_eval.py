"""Agent-selection eval: does the Super Agent pick the right agents (reuse vs create) for a requirement?

For each case it runs the real `analyze` + `match_subtask` steps (the same code a task runs) against a frozen copy of
the Agent Repository (library.db) and grades the decisions against the case's expected agents. Nothing is executed:
no agent runs, nothing is saved, AX and the LiteLLM Proxy are off.

    .venv/bin/python evals/agent_selection/run_eval.py --variant baseline --model claude-code/opus --reps 2
    .venv/bin/python evals/agent_selection/run_eval.py --variant v1 --model claude-code/sonnet --cases h-translate-fr,n-nda

Output (read by the report builder): <repo>/.claude/hillclimb/agent_selection/<variant>/
    results.jsonl            one row per (case, rep)
    traces/<id>_rep<k>.json  every model call (system, user, assistant)
    errors.jsonl             failed attempts (not scored; re-run on resume)

Re-running skips (case, rep) pairs already in results.jsonl. The runner refuses to start when it, the Super Agent code
it exercises, or the cases have changed since the last `--approve-harness` (that flag is the user's to pass).
"""

import argparse
import asyncio
import hashlib
import json
import os
import random
import shutil
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parents[1]
REPO = BACKEND.parent
FLOW = REPO / ".claude" / "hillclimb" / "agent_selection"
STATE = FLOW / "_state.json"
APPROVAL = FLOW / ".harness_approved"

# What a served model id may look like for each requested model (the CLI resolves aliases to snapshots).
SERVED = {"claude-code/opus": "claude-opus", "claude-code/sonnet": "claude-sonnet", "claude-code/haiku": "claude-haiku"}


def _sha(paths: list[Path]) -> str:
    h = hashlib.sha256()
    for p in sorted(paths):
        h.update(str(p.relative_to(REPO)).encode())
        h.update(p.read_bytes() if p.exists() else b"<missing>")
    return h.hexdigest()


def harness_files() -> list[Path]:
    state = json.loads(STATE.read_text())
    return [Path(__file__).resolve(), *(REPO / p for p in state.get("harness_paths", []))]


def check_harness(approve: bool) -> None:
    digest = _sha(harness_files())
    if approve:
        APPROVAL.write_text(digest + "\n")
        print(f"harness approved ({digest[:12]})")
        return
    if not APPROVAL.exists() or APPROVAL.read_text().strip() != digest:
        print("The eval harness changed (or was never approved). Review it, then run once with --approve-harness.",
              file=sys.stderr)  # fmt: skip
        sys.exit(2)


def setup_env(tmp: Path) -> None:
    """Point the app at a scratch copy of the frozen library and turn off everything outside the selection step."""
    db = tmp / "library.db"
    shutil.copy(HERE / "library.db", db)
    os.environ.update({
        "AF_DATABASE_URL": f"sqlite+aiosqlite:///{db}",
        "AF_DATA_DIR": str(tmp / "data"),
        "AF_EMBEDDING_CACHE_DIR": str(BACKEND / "data" / "models"),
        "AF_LITELLM_PROXY_URL": "",
        "AF_AGENT_REPO": "",
        "AF_SEED": "false",
        "AF_PLUGIN_SERVER": "false",
        "AF_LANGFUSE_ENV_FILE": str(tmp / "no-langfuse.env"),
    })  # fmt: skip
    for k in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST"):
        os.environ.pop(k, None)


def grade(case: dict, decisions: list[dict], library: set[str]) -> tuple[dict, str]:
    """Each `need` is satisfied by a reuse of one of its accepted agents, or (create) by a newly designed agent.
    Reusing a library agent nobody asked for is a false reuse; creating more agents than the case needs is an
    unneeded create. A later subtask reusing an agent designed earlier in the same task counts as part of that create.
    """
    reused = [d["agent_id"] for d in decisions if d["action"] == "reuse" and d["agent_id"] in library]
    created = [d for d in decisions if d["action"] == "create"]
    needs = case["needs"]
    allowed = {a for n in needs for a in n.get("accept", [])} | set(case.get("allow_extra", []))
    missing = [n["accept"] for n in needs if "accept" in n and not set(n["accept"]) & set(reused)]
    want_create = sum(1 for n in needs if n.get("create"))
    wrong = sorted({a for a in reused if a not in allowed})
    g = {
        "correct": 0,
        "false_reuse": int(bool(wrong)),
        "missed_reuse": int(bool(missing)),
        "unneeded_create": int(len(created) > want_create),
    }
    create_ok = len(created) >= want_create
    g["correct"] = int(not missing and create_ok and not wrong and not g["unneeded_create"])
    picked = ", ".join(f"{d['subtask_id']}: {d['action']} {d['agent_name']} ({d['score'] if d['score'] is not None else '-'})"
                       for d in decisions) or "no subtasks"  # fmt: skip
    why = [f"picked {picked}"]
    if missing:
        why.append("missed: " + "; ".join(" or ".join(m) for m in missing))
    if wrong:
        why.append("not expected: " + ", ".join(wrong))
    if not create_ok:
        why.append(f"needed {want_create} new agent(s), created {len(created)}")
    if g["unneeded_create"]:
        why.append(f"created {len(created)} new agent(s), case needs {want_create}")
    return g, "; ".join(why)


async def run_case(case: dict, rep: int, model: str, timeout_s: float, library: set[str]) -> dict:
    from app import db
    from app.llm.gateway import LLMGateway
    from app.orchestrator.matcher import match_subtask
    from app.orchestrator.super_agent import analyze
    from app.runtime.context import TaskRun
    from app.schemas import RuntimeSettings
    from app.services import tasks as task_svc

    calls: list[dict] = []

    class RecordingGateway(LLMGateway):
        async def complete(self, **kw):
            t0 = time.monotonic()
            resp = await super().complete(**kw)
            hidden = getattr(resp.raw, "_hidden_params", {}) or {}
            calls.append({"purpose": kw.get("purpose"), "messages": kw["messages"], "content": resp.content,
                          "latency_s": time.monotonic() - t0, "in": resp.usage.tokens_in, "out": resp.usage.tokens_out,
                          "cost": resp.usage.cost_usd, "served": hidden.get("served_models") or [],
                          "finish": resp.finish_reason})  # fmt: skip
            return resp

    settings = RuntimeSettings(default_model=model, orchestrator_model=model, reasoning_effort="medium",
                               match_threshold=0.75, max_turns=1000, max_cost_usd=1000, max_tokens=10_000_000)  # fmt: skip
    settings.ax.enabled = False
    async with db.SessionLocal() as s:
        task = await task_svc.create_task(s, case["requirement"], require_approval=False)
    run = TaskRun(task.id, settings, gateway=RecordingGateway())

    async def select() -> tuple[list, list[dict]]:
        analysis = await analyze(run, case["requirement"])
        reserved: dict = {}
        out = []
        for sub in analysis.subtasks:
            d = await match_subtask(run, sub, reserved)
            out.append({"subtask_id": sub.id, "subtask": sub.description, "action": d.action, "agent_id": d.agent_id,
                        "agent_name": d.agent_name, "score": d.score,
                        "candidates": [{k: c[k] for k in ("agent_id", "score", "similarity")} for c in d.candidates]})  # fmt: skip
        return analysis.subtasks, out

    t0 = time.monotonic()
    try:
        subtasks, decisions = await asyncio.wait_for(select(), timeout_s)
    finally:
        shutil.rmtree(run.workspace, ignore_errors=True)
    elapsed = time.monotonic() - t0

    served = sorted({m for c in calls for m in c["served"]})
    main = [m for m in served if m.startswith(SERVED.get(model, ""))]
    if model in SERVED and not main:
        raise ModelMismatch(f"asked for {model}, served {served or 'unknown'}", calls)
    g, why = grade(case, decisions, library)
    scores = [d["score"] for d in decisions if d["score"] is not None]
    transcript = []
    for c in calls:
        for m in c["messages"]:
            transcript.append({"role": m["role"], "content": f"[{c['purpose']}]\n{m['content']}" if m["role"] == "system" else m["content"]})
        transcript.append({"role": "assistant", "content": c["content"]})
    transcript.append({"role": "assistant", "content": "**Grade**: " + why + "\n\n```json\n" + json.dumps(decisions, indent=2) + "\n```"})
    return {
        "row": {
            "prompt_id": case["id"], "rep": rep, "prompt": case["requirement"], "tags": case["tags"], "status": "ok",
            "stop_reason": calls[-1]["finish"] if calls else None, "grade": g, "explanation": {"correct": why},
            "model": main[0] if main else model, "served_models": served,
            "usage": {"input_tokens": sum(c["in"] for c in calls), "output_tokens": sum(c["out"] for c in calls)},
            "latency_s": round(elapsed, 2), "in_tokens": sum(c["in"] for c in calls),
            "out_tokens": sum(c["out"] for c in calls), "cost_usd": round(sum(c["cost"] for c in calls), 6),
            "n_subtasks": len(subtasks), "llm_calls": len(calls),
            "match_score": round(sum(scores) / len(scores), 3) if scores else None,
            "meta": {"decisions": decisions, "note": case.get("note", "")},
        },
        "transcript": transcript,
    }


class ModelMismatch(Exception):
    def __init__(self, msg: str, calls: list[dict]):
        super().__init__(msg)
        self.calls = calls


def _classify(e: BaseException) -> str:
    text = str(e).lower()
    if isinstance(e, asyncio.TimeoutError):
        return "timeout"
    if isinstance(e, ModelMismatch):
        return "served_model_mismatch"
    if "usage limit" in text or "rate limit" in text or "429" in text or "overloaded" in text:
        return "rate_limited"
    if "declined" in text or "refusal" in text:
        return "refusal"
    if "could not get valid json" in text:
        return "invalid_output"
    return "harness_error"


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--variant", required=True, help="baseline | v1 | v2 ...")
    ap.add_argument("--model", required=True, help="orchestrator model, e.g. claude-code/opus")
    ap.add_argument("--reps", type=int, default=2)
    ap.add_argument("--timeout-s", type=float, default=600, help="wall-clock ceiling per (case, rep)")
    ap.add_argument("--cases", default="", help="comma-separated case ids (default: all)")
    ap.add_argument("--concurrency", type=int, default=3)
    ap.add_argument("--retries", type=int, default=2, help="retries per attempt on rate limits / harness errors")
    ap.add_argument("--approve-harness", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.variant != "baseline" and not (args.variant[:1] == "v" and args.variant[1:].isdigit()):
        ap.error("--variant must be 'baseline' or v<N>")

    check_harness(args.approve_harness)
    if args.approve_harness:
        return

    cases = [json.loads(line) for line in (HERE / "cases.jsonl").read_text().splitlines() if line.strip()]
    if args.cases:
        want = set(args.cases.split(","))
        cases = [c for c in cases if c["id"] in want]
    out = FLOW / args.variant
    (out / "traces").mkdir(parents=True, exist_ok=True)
    done = set()
    if (out / "results.jsonl").exists():
        for line in (out / "results.jsonl").read_text().splitlines():
            if line.strip():
                r = json.loads(line)
                done.add((r["prompt_id"], r["rep"]))
    todo = [(c, k) for c in cases for k in range(args.reps) if (c["id"], k) not in done]
    print(f"{args.variant}: {args.model}, {len(cases)} cases x {args.reps} reps, {len(todo)} to run")

    tmp = Path(tempfile.mkdtemp(prefix="af-eval-"))
    setup_env(tmp)
    sys.path.insert(0, str(BACKEND))
    os.chdir(BACKEND)  # .env and relative paths resolve as in the app
    from app import db
    from app.models import Agent

    db.init_engine()
    await db.create_all()
    from sqlalchemy import select

    async with db.SessionLocal() as s:
        library = set((await s.execute(select(Agent.id))).scalars())

    sem = asyncio.Semaphore(args.concurrency)
    lock = asyncio.Lock()
    tally = {"ok": 0, "correct": 0, "errors": 0}

    async def one(case: dict, rep: int) -> None:
        async with sem:
            for attempt in range(args.retries + 1):
                try:
                    res = await run_case(case, rep, args.model, args.timeout_s, library)
                except Exception as e:  # noqa: BLE001  (every failure is recorded, none is scored)
                    cls = _classify(e)
                    async with lock:
                        with open(out / "errors.jsonl", "a") as f:
                            f.write(json.dumps({"prompt_id": case["id"], "rep": rep, "attempt": attempt,
                                                "failure_class": cls, "error": str(e)[:500], "model": args.model}) + "\n")  # fmt: skip
                        tally["errors"] += 1
                    print(f"  ! {case['id']} rep{rep}: {cls}: {str(e)[:120]}")
                    if cls in ("rate_limited", "harness_error") and attempt < args.retries:
                        await asyncio.sleep(min(60, 5 * 2**attempt) * (0.5 + random.random()))
                        continue
                    return
                async with lock:
                    (out / "traces" / f"{case['id']}_rep{rep}.json").write_text(json.dumps(res["transcript"], indent=1))
                    with open(out / "results.jsonl", "a") as f:
                        f.write(json.dumps(res["row"]) + "\n")
                    tally["ok"] += 1
                    tally["correct"] += res["row"]["grade"]["correct"]
                r = res["row"]
                print(f"  {'✓' if r['grade']['correct'] else '✗'} {case['id']} rep{rep} ({r['latency_s']}s) {r['explanation']['correct'][:140]}")
                return

    try:
        await asyncio.gather(*(one(c, k) for c, k in todo))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"done: {tally['correct']}/{tally['ok']} correct, {tally['errors']} failed attempts")


if __name__ == "__main__":
    asyncio.run(main())
