import asyncio
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from app.ax import runner as ax_runner
from tests.conftest import wait_task

CLAUDE_SECRET = "sk-ant-oat01-FAKESUBSCRIPTIONTOKENxyz"
GITHUB_SECRET = "ghp_FAKEGITHUBTOKEN1234567890"


@pytest.fixture
def fake_ax(tmp_path, monkeypatch):
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "claude-token").write_text(CLAUDE_SECRET + "\n")
    (secrets / "github-token").write_text(GITHUB_SECRET)
    bins = {}
    for tool in ("ax", "ate"):
        exe = tmp_path / f"fake-{tool}"
        exe.write_text(f"#!/bin/sh\nexec {sys.executable} {Path(__file__).parent / 'fake_ax.py'} {tool} \"$@\"\n")
        exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
        bins[tool] = str(exe)
    monkeypatch.setenv("FAKE_AX_DIR", str(tmp_path))
    monkeypatch.setattr(ax_runner, "POLL_SECONDS", 0.05)
    monkeypatch.setattr(ax_runner, "PARK_DELAY", 0.1)
    return {"dir": tmp_path, "secrets": str(secrets), **bins}


def state(fake):
    return json.loads((fake["dir"] / "state.json").read_text())


async def enable_ax(client, fake, **ax):
    s = (await client.get("/api/settings")).json()
    s.update(default_model="mock/echo", orchestrator_model="mock/echo")
    s["ax"] = {**s["ax"], "enabled": True, "ax_bin": fake["ax"], "ate_bin": fake["ate"], "secrets_dir": fake["secrets"], **ax}
    await client.put("/api/settings", json=s)


async def run_repo_engineer(client, text, **body):
    r = await client.post("/api/agents/agt_repo_engineer/run", json={"requirement": text, **body})
    return r.json()["id"]


async def wait_for(client, tid, pred, timeout=15):
    for _ in range(int(timeout / 0.05)):
        t = (await client.get(f"/api/tasks/{tid}")).json()
        if pred(t):
            return t
        await asyncio.sleep(0.05)
    raise AssertionError(f"condition not met; task status {t['status']}, steps {[s['status'] for s in t['steps']]}")


async def assert_no_secrets_leaked(client, tid, fake):
    task = (await client.get(f"/api/tasks/{tid}")).json()
    events = (await client.get(f"/api/tasks/{tid}/events")).json()
    blob = json.dumps([task, events])
    assert CLAUDE_SECRET not in blob and GITHUB_SECRET not in blob
    for applied in state(fake)["applied"]:
        assert not Path(applied["path"]).exists(), "rendered manifest must be deleted after ax apply"
        assert applied["mode"] == "0o600"


async def test_push_flow_with_review(client, fake_ax):
    await enable_ax(client, fake_ax)
    tid = await run_repo_engineer(client, "Add a slugify(title) function to app.py.")
    t = await wait_for(client, tid, lambda t: t["steps"] and t["steps"][0]["status"] == "awaiting_review")
    ax = t["steps"][0]["ax"]
    assert ax["diffstat"] == "1 file changed, 3 insertions(+)" and ax["verdict"].startswith("APPROVE")
    assert ax["diff"] == ["+def slugify(title):", "+    return title.lower()"]
    await asyncio.sleep(0.3)
    calls = state(fake_ax)["calls"]
    assert ["ate", "suspend", "actor", ax["name"], "-a", "default"] in calls, "waiting sandbox should be suspended"

    r = await client.post(f"/api/tasks/{tid}/steps/s1/review", json={"decision": "push"})
    assert r.status_code == 200
    t = await wait_task(client, tid)
    assert t["status"] == "completed", t
    out = t["output"]
    assert "Added slugify()" in out and "pushed `abc1234`" in out and "AI review: APPROVE" in out
    assert t["steps"][0]["ax"]["pushed"]["branch"].startswith("af/")
    assert t["cost_usd"] == pytest.approx(0.042)
    # events mirror the sandbox: thoughts, Claude's tool calls and results
    types = [e["type"] for e in (await client.get(f"/api/tasks/{tid}/events")).json()]
    assert {"ax_status", "tool_call", "tool_result", "agent_thought"} <= set(types)
    # the manifest carried the agent's profile and the subscription token, and the sandbox was deleted
    applied = state(fake_ax)["applied"][0]
    assert {"CLAUDE_CODE_OAUTH_TOKEN", "REPO_URL", "ROLE_INSTRUCTIONS", "ALLOWED_TOOLS", "AF_SKILLS_B64", "PUSH"} <= set(applied["env_names"])
    assert applied["resources"]["limits"] == {"cpu": "1", "memory": "1Gi"}
    assert ax["name"] in state(fake_ax).get("deleted", [])
    await assert_no_secrets_leaked(client, tid, fake_ax)


async def test_approve_without_push(client, fake_ax):
    await enable_ax(client, fake_ax)
    tid = await run_repo_engineer(client, "Add slugify.")
    await wait_for(client, tid, lambda t: t["steps"] and t["steps"][0]["status"] == "awaiting_review")
    await client.post(f"/api/tasks/{tid}/steps/s1/review", json={"decision": "nopush"})
    t = await wait_task(client, tid)
    assert t["status"] == "completed" and "committed, not pushed" in t["output"]
    assert t["steps"][0]["ax"]["pushed"] is None


async def test_reject(client, fake_ax):
    await enable_ax(client, fake_ax)
    tid = await run_repo_engineer(client, "Add slugify.")
    await wait_for(client, tid, lambda t: t["steps"] and t["steps"][0]["status"] == "awaiting_review")
    await client.post(f"/api/tasks/{tid}/steps/s1/review", json={"decision": "reject"})
    t = await wait_task(client, tid)
    assert t["status"] == "failed" and "rejected in review" in t["steps"][0]["error"]


async def test_no_push_option_skips_review(client, fake_ax):
    await enable_ax(client, fake_ax)
    tid = await run_repo_engineer(client, "Add slugify.", ax_push=False)
    t = await wait_task(client, tid)
    assert t["status"] == "completed" and "diff only" in t["output"]
    assert t["steps"][0]["ax"]["diffstat"] == "1 file changed, 3 insertions(+)"
    assert "PUSH" in state(fake_ax)["applied"][0]["env_names"]


async def test_sandbox_failure(client, fake_ax):
    await enable_ax(client, fake_ax)
    tid = await run_repo_engineer(client, "BREAK please")
    t = await wait_task(client, tid)
    assert t["status"] == "failed" and "reported a failure" in t["steps"][0]["error"]


async def test_api_key_is_refused(client, fake_ax):
    (Path(fake_ax["secrets"]) / "claude-token").write_text("sk-ant-api03-SOMEAPIKEY")
    await enable_ax(client, fake_ax)
    tid = await run_repo_engineer(client, "Add slugify.")
    t = await wait_task(client, tid)
    assert t["status"] == "failed" and "claude setup-token" in t["steps"][0]["error"]
    assert "sk-ant-api03-SOMEAPIKEY" not in json.dumps(t)
    assert not (fake_ax["dir"] / "state.json").exists() or not state(fake_ax)["applied"]


async def test_ax_off(client, mock_models):
    r = await client.post("/api/agents/agt_repo_engineer/run", json={"requirement": "Add slugify."})
    t = await wait_task(client, r.json()["id"])
    assert t["status"] == "failed" and "turned off" in t["steps"][0]["error"]


async def test_super_agent_skips_ax_agents_when_off(client, mock_models, gateway):
    # The mock matcher would pick the Repo Engineer for a "python code" task if it were a candidate.
    seen = {}

    def rerank(messages, tools, hint):
        seen["ids"] = [c["agent_id"] for c in hint["candidates"]]
        return json.dumps({"ranking": [{"agent_id": i, "score": 0.9, "reasoning": "x"} for i in seen["ids"]]})

    gateway.mock.handlers["rerank"] = rerank
    r = await client.post("/api/tasks", json={"requirement": "Change the python code in the repository branch"})
    await wait_task(client, r.json()["id"])
    assert "agt_repo_engineer" not in seen["ids"]


async def test_status_endpoint_never_shows_tokens(client, fake_ax):
    await enable_ax(client, fake_ax)
    st = (await client.get("/api/ax/status")).json()
    assert st["enabled"] and st["cluster"] == {"ok": True, "workers": 2}
    assert st["secrets"] == {"claude-token": "subscription token", "github-token": "present"}
    assert CLAUDE_SECRET not in json.dumps(st)
