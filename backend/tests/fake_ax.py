"""Stand-in for the `ax` and `kubectl ate` CLIs in tests (first argument: "ax" or "ate").

State lives in $FAKE_AX_DIR/state.json. Each `logs actors` call advances the simulated sandbox one tick.
The agent's script is chosen from the task: PUSH=1 waits for a review decision; a prompt containing "BREAK"
makes the sandbox report a failure.
"""

import json
import os
import sys
from pathlib import Path

STATE = Path(os.environ["FAKE_AX_DIR"]) / "state.json"


def load():
    return json.loads(STATE.read_text()) if STATE.exists() else {"actors": {}, "calls": [], "applied": []}


def save(st):
    STATE.write_text(json.dumps(st))


def line(msg=None, **rec):
    return json.dumps({"time": "2026-10-24T10:00:00Z", **({"message": msg} if msg is not None else {}), **rec})


def script(env, decision):
    yield line("AX-SAY: Loaded skills: write-code run-python")
    yield line("AX-STEP: clone")
    yield line("AX-STEP: claude")
    if "BREAK" in env["TASK_PROMPT"]:
        yield line("AX-STEP: failed claude")
        return
    yield line(type="assistant", message={"content": [
        {"type": "text", "text": "I'll add the function to app.py."},
        {"type": "tool_use", "id": "tu_1", "name": "Edit", "input": {"file_path": "app.py"}}]})
    yield line(type="user", message={"content": [{"type": "tool_result", "tool_use_id": "tu_1", "content": "ok"}]})
    yield line(type="result", result="Added slugify() to app.py and checked it with python3.",
               total_cost_usd=0.042, usage={"input_tokens": 900, "output_tokens": 120})
    yield line("AX-STEP: summary")
    yield line("AX-SAY:  app.py | 3 +++")
    yield line("AX-DIFF: +def slugify(title):")
    yield line("AX-DIFF: +    return title.lower()")
    yield line("AX-STEP: ai-review")
    yield line("AX-STEP: verdict APPROVE: small, focused change")
    stat = "1 file changed, 3 insertions(+)"
    if env["PUSH"] != "1":
        yield line(f"AX-STEP: done diff only · {stat}")
        return
    yield line(f"AX-STEP: review {stat}")
    if decision is None:
        return  # waits here until a decision arrives
    yield line(f"AX-STEP: approved {decision}")
    yield line("AX-STEP: commit")
    if decision == "push":
        yield line("AX-STEP: push")
        yield line(f"AX-STEP: done pushed abc1234 {env['TASK_BRANCH']} · {stat}")
    else:
        yield line(f"AX-STEP: done committed, not pushed · abc1234 · {stat}")


def main(argv):
    tool, args = argv[0], [a for a in argv[1:]]
    if "--context" in args:
        i = args.index("--context")
        del args[i:i + 2]
    st = load()
    st["calls"].append([tool, *args])
    out, rc = "", 0
    if tool == "ax" and args[0] == "apply":
        path = args[args.index("-f") + 1]
        manifest = json.loads(Path(path).read_text())
        mode = oct(os.stat(path).st_mode & 0o777)
        env = {e["name"]: e["value"] for e in manifest["spec"]["env"]}
        name = manifest["metadata"]["name"]
        st["actors"][name] = {"state": "SUSPENDED", "env": env, "tick": 0, "decision": None, "started": False}
        st["applied"].append({"name": name, "path": path, "mode": mode, "env_names": sorted(env),
                              "resources": manifest["spec"]["resources"], "image": manifest["spec"]["image"]})
        out = "task created (spec would be echoed here)"
    elif tool == "ax" and args[:2] == ["resume", "task"]:
        a = st["actors"][args[2]]
        a["state"], a["started"] = "RUNNING", True
    elif tool == "ax" and args[0] == "ssh":
        name = args[1]
        cmd = args[args.index("--") + 1:]
        text = cmd[-1]
        decision = text.split("printf %s ")[1].split(" > ")[0].strip("'")
        st["actors"][name]["decision"] = decision
    elif tool == "ax" and args[:2] == ["delete", "task"]:
        st["actors"].pop(args[2], None)
        st.setdefault("deleted", []).append(args[2])
    elif tool == "ate" and args[:2] == ["get", "actors"] and len(args) > 2 and not args[2].startswith("-"):
        rc = 0 if args[2] in st["actors"] else 1
    elif tool == "ate" and args[:2] == ["get", "actors"]:
        out = json.dumps({"actors": [
            {"metadata": {"name": n}, "status": {"state": f"ACTOR_STATE_{a['state']}",
                                                 "workerAssignment": {"workerPod": "pool-1", "nodeName": "kind-worker"}}}
            for n, a in st["actors"].items()]})
    elif tool == "ate" and args[:2] == ["get", "workers"]:
        out = json.dumps({"workers": [{}, {}]})
    elif tool == "ate" and args[0] == "create":
        pass
    elif tool == "ate" and args[0] in ("suspend", "resume", "pause") and args[1] == "actor":
        st["actors"][args[2]]["state"] = {"suspend": "SUSPENDED", "pause": "PAUSED", "resume": "RUNNING"}[args[0]]
    elif tool == "ate" and args[:2] == ["logs", "actors"]:
        a = st["actors"].get(args[2])
        if a is None:
            rc = 1
        else:
            if a["state"] == "RUNNING":
                a["tick"] += 1
            lines = list(script(a["env"], a["decision"]))
            out = "\n".join(lines[: a["tick"] * 4])
    elif tool == "ate" and args[:2] == ["delete", "actor"]:
        st["actors"].pop(args[2], None)
    save(st)
    print(out)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
