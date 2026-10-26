"""End-to-end demo against a running Agent Factory.

    uv run python scripts/demo.py                        # http://localhost:8080 (docker compose)
    uv run python scripts/demo.py --base http://localhost:8000
    uv run python scripts/demo.py --mock                 # switch models to mock/echo first (no API key needed)

1. A requirement no seeded agent covers   -> the Super Agent creates a new agent
2. A similar requirement                  -> the agent from step 1 is reused
3. A requirement needing 3 capabilities   -> runs as a multi-agent task (research -> write -> review)
"""

import argparse
import json
import sys
import time

import httpx

SCENARIOS = [
    ("create", "Translate this product description into French: \"Our lightweight hiking backpack keeps your gear "
               "dry in any weather and fits comfortably on long trails.\""),
    ("reuse", "Translate our refund policy into Spanish: \"You can return any item within 30 days for a full refund. "
              "Items must be unused and in their original packaging.\""),
    ("multi", "Research the main benefits and drawbacks of solid-state batteries for electric vehicles, then write a "
              "short report (about 300 words) and review it for accuracy."),
]


def wait(c: httpx.Client, task_id: str, timeout: float = 900) -> dict:
    end = time.time() + timeout
    with c.stream("GET", f"/api/tasks/{task_id}/stream", timeout=timeout) as r:
        for line in r.iter_lines():
            if not line.startswith("data:"):
                continue
            ev = json.loads(line[5:])
            if "type" not in ev:  # keep-alive ping
                continue
            if ev["type"] == "decision":
                d = ev["data"]["decision"]
                score = f"{d['score']:.2f}" if d["score"] is not None else "n/a"
                print(f"   decision [{d['subtask_id']}]: {d['action'].upper():6} {d['agent_name']}  (score {score}, threshold {d['threshold']})")
            elif ev["type"] == "agent_created":
                a = ev["data"]["agent"]
                print(f"   created agent {a['id']}: {a['name']}  skills={[s['skill_id'] for s in a['skills']]}")
            elif ev["type"] == "message" and ev["data"]["type"] in ("request", "handoff") and ev["data"]["from_agent"] not in ("user",):
                d = ev["data"]
                print(f"   message: {d['from_agent']} -> {d['to_agent']} ({d['type']})")
            elif ev["type"] == "task_end" or time.time() > end:
                break
    return c.get(f"/api/tasks/{task_id}").json()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8080")
    ap.add_argument("--mock", action="store_true", help="use the offline mock model")
    args = ap.parse_args()
    c = httpx.Client(base_url=args.base, timeout=30)

    if args.mock:
        s = c.get("/api/settings").json()
        s.update(default_model="mock/echo", orchestrator_model="mock/echo")
        c.put("/api/settings", json=s).raise_for_status()
        print("Models switched to mock/echo\n")

    created_id = None
    ok = True
    for kind, req in SCENARIOS:
        print(f"== [{kind}] {req[:90]}…")
        t = c.post("/api/tasks", json={"requirement": req, "require_approval": False}).json()
        t = wait(c, t["id"])
        print(f"   status={t['status']} strategy={(t['plan'] or {}).get('strategy')} steps={len(t['steps'])} "
              f"messages={len(t['messages'])} tokens={t['tokens_in'] + t['tokens_out']} cost=${t['cost_usd']:.4f}")
        print(f"   view: {args.base}/tasks/{t['id']}\n")
        if kind == "create":
            made = [d for d in t["decisions"] if d["action"] == "create"]
            created_id = made[0]["agent_id"] if made else None
            ok &= bool(created_id)
        elif kind == "reuse":
            ok &= any(d["action"] == "reuse" and d["agent_id"] == created_id for d in t["decisions"])
        else:
            ok &= len({s["agent_id"] for s in t["steps"]}) >= 2 and t["status"] == "completed"

    print("Demo checks:", "PASSED" if ok else "did not all pass (see decisions above)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
