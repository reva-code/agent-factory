"""AX mode: the Super Agent and every agent run as long-lived AX actors.

The actor server runs in-process (requests are routed to it instead of through the atenet router), the AX CLIs
are faked (tests/fake_ax.py) and model calls inside the actor use the fake Claude Code CLI.
"""

import asyncio
import json

import httpx
import pytest

from app.actor import server as actor_server
from app.ax import actors
from tests.conftest import wait_task
from tests.test_ax import fake_ax, state  # noqa: F401  (fixture)
from tests.test_claude_code import fake_claude  # noqa: F401  (fixture)


@pytest.fixture
def ax_mode(fake_ax, fake_claude, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setattr(actors.pool, "transport", httpx.ASGITransport(app=actor_server.app))
    monkeypatch.setattr(actors.pool, "known", set())
    monkeypatch.setattr(actors.pool, "last_used", {})
    monkeypatch.setattr(actors, "POLL_SECONDS", 0.02)
    monkeypatch.setattr(actor_server, "WORK", tmp_path / "actor-work")
    return fake_ax


async def enable(client, fake, **ax):
    s = (await client.get("/api/settings")).json()
    s.update(default_model="claude-code/opus", orchestrator_model="claude-code/opus")
    s["guards"] = {k: {**v, "enabled": False} for k, v in s["guards"].items()}
    s["ax"] = {**s["ax"], "enabled": True, "run_all_agents": True, "ax_bin": fake["ax"], "ate_bin": fake["ate"],
               "secrets_dir": fake["secrets"], **ax}
    await client.put("/api/settings", json=s)


async def test_agent_step_runs_in_its_actor(client, ax_mode):
    await enable(client, ax_mode)
    r = await client.post("/api/agents/agt_engineer/run", json={"requirement": "Run some python please"})
    t = await wait_task(client, r.json()["id"])
    assert t["status"] == "completed", t
    # the fake Claude asked for run_python; the tool ran inside the actor and its result came back
    assert t["output"].startswith("Done.") and "42" in t["output"]
    st = state(ax_mode)
    applied = {a["name"]: a for a in st["applied"]}
    assert "af-agt-engineer" in applied
    assert applied["af-agt-engineer"]["image"] == "localhost:5001/af-agent-runtime:latest"
    assert "CLAUDE_CODE_OAUTH_TOKEN" in applied["af-agt-engineer"]["env_names"]
    events = (await client.get(f"/api/tasks/{t['id']}/events")).json()
    acts = [e["data"]["activity"] for e in events if e["type"] == "actor_activity"]
    assert acts[:2] == ["starting", "working"] and acts[-1] == "idle"
    assert any(e["type"] == "tool_call" and e["data"]["tool"] == "run_python" for e in events)
    assert t["tokens_in"] > 0  # usage reported by the actor is charged to the task

    # a second step reuses the same actor (no new apply)
    r = await client.post("/api/agents/agt_engineer/run", json={"requirement": "Run some python please"})
    await wait_task(client, r.json()["id"])
    assert [a["name"] for a in state(ax_mode)["applied"]].count("af-agt-engineer") == 1


async def test_files_written_in_the_actor_come_back(tmp_path, monkeypatch):
    """Each actor has its own filesystem: files go in with the job and the ones the agent changed come back."""
    monkeypatch.setattr(actor_server, "WORK", tmp_path)

    def agent(msgs, tools, hint):
        if msgs[-1]["role"] == "tool":
            return "saved"
        return "writing", [("write_file", {"path": "report.md", "content": "# Tea\nGood."})]

    actor_server.gateway.mock.handlers["agent"] = agent
    job = {"id": "job_files", "kind": "agent", "task_id": "tsk_f", "step_id": "t2", "instruction": "write",
           "agent": {"id": "agt_writer", "name": "Writer", "skills": [
               {"skill_id": "write_file", "name": "Write File", "tool_impl": "write_file",
                "tool": {"name": "write_file", "description": "w", "parameters": {"type": "object", "properties": {}}}}]},
           "settings": {"default_model": "mock/echo"}, "files": {"notes.txt": "from the researcher"}}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=actor_server.app), base_url="http://a") as c:
        await c.post("/jobs", json=job)
        for _ in range(100):
            d = (await c.get("/jobs/job_files")).json()
            if d["status"] != "running":
                break
            await asyncio.sleep(0.02)
    actor_server.gateway.mock.handlers.pop("agent")
    assert d["status"] == "done", d
    assert (tmp_path / "tsk_f" / "notes.txt").read_text() == "from the researcher"  # input file was provided
    assert d["result"]["files"] == {"report.md": "# Tea\nGood."}  # only the changed file comes back


async def test_idle_actors_are_suspended(client, ax_mode):
    await enable(client, ax_mode, idle_suspend_seconds=0)
    r = await client.post("/api/agents/agt_writer/run", json={"requirement": "Write a haiku"})
    await wait_task(client, r.json()["id"])
    suspended = await actors.pool.suspend_idle_once()
    assert suspended == ["af-agt-writer"]
    assert ["ate", "suspend", "actor", "af-agt-writer", "-a", "default"] in state(ax_mode)["calls"]


async def test_actor_that_gets_work_while_being_checked_is_not_suspended(client, ax_mode, monkeypatch):
    """With idle_suspend_seconds=0, a job can start while the suspender fetches the actor's state."""
    await enable(client, ax_mode, idle_suspend_seconds=0)
    r = await client.post("/api/agents/agt_writer/run", json={"requirement": "Write a haiku"})
    await wait_task(client, r.json()["id"])

    pool = actors.pool
    real_factory = pool.client_factory

    def factory(s):
        cli = real_factory(s)
        real_actor = cli.actor

        async def actor_then_new_job(name):
            result = await real_actor(name)
            pool.acquire(name)  # the next job arrives right now
            return result

        cli.actor = actor_then_new_job
        return cli

    monkeypatch.setattr(pool, "client_factory", factory)
    assert await pool.suspend_idle_once() == []
    assert ["ate", "suspend", "actor", "af-agt-writer", "-a", "default"] not in state(ax_mode)["calls"]
    pool.release("af-agt-writer")


async def test_super_agent_thinks_in_its_actor(client, ax_mode):
    from app.runtime.context import TaskRun
    from app.services.settings import get_settings
    from app import db

    await enable(client, ax_mode)
    async with db.SessionLocal() as s:
        settings = await get_settings(s)
        from app.services.tasks import create_task

        task = await create_task(s, "x", False)
    run = TaskRun(task.id, settings)
    assert isinstance(run.gateway, actors.AXGateway)
    resp = await run.gateway.complete(model="claude-code/opus", messages=[{"role": "user", "content": "plan this"}],
                                      purpose="analyze")
    assert resp.content == "echo: plan this"
    assert "af-super-agent" in {a["name"] for a in state(ax_mode)["applied"]}
    # guard checks are not Super Agent thinking: they stay on the backend
    before = len(state(ax_mode)["calls"])
    await run.gateway.complete(model="claude-code/haiku", messages=[{"role": "user", "content": "hi"}], purpose="guard_pii")
    assert all(c[:2] != ["ax", "apply"] for c in state(ax_mode)["calls"][before:])


async def test_ax_mode_off_runs_locally(client, mock_models):
    r = await client.post("/api/agents/agt_writer/run", json={"requirement": "Write a haiku"})
    t = await wait_task(client, r.json()["id"])
    assert t["status"] == "completed"
    events = (await client.get(f"/api/tasks/{t['id']}/events")).json()
    assert not any(e["type"] == "actor_activity" for e in events)


async def test_actor_external_tool_round_trip(tmp_path, monkeypatch):
    """Collaboration tools pause the job until the coordinator posts the answer."""
    monkeypatch.setattr(actor_server, "WORK", tmp_path)

    def agent(msgs, tools, hint):
        if msgs[-1]["role"] == "tool":
            return "final: " + msgs[-1]["content"]
        return "asking", [("ask_agent", {"agent_id": "agt_researcher", "question": "Is tea healthy?"})]

    actor_server.gateway.mock.handlers["agent"] = agent
    job = {"id": "job_ext", "kind": "agent", "task_id": "tsk_x", "step_id": "t1", "instruction": "write",
           "agent": {"id": "agt_writer", "name": "Writer", "skills": []},
           "settings": {"default_model": "mock/echo"},
           "external_tools": [{"name": "ask_agent", "description": "ask", "parameters": {"type": "object", "properties": {}}}]}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=actor_server.app), base_url="http://a") as c:
        assert (await c.post("/jobs", json=job)).status_code == 202
        call = None
        for _ in range(100):
            d = (await c.get("/jobs/job_ext")).json()
            call = next((e for e in d["events"] if e["type"] == "external_call"), None)
            if call:
                break
            await asyncio.sleep(0.02)
        assert d["status"] == "waiting" and call["data"]["args"]["question"] == "Is tea healthy?"
        await c.post("/jobs/job_ext/tool_results", json={"call_id": call["data"]["call_id"], "result": "Yes, mostly."})
        for _ in range(100):
            d = (await c.get("/jobs/job_ext")).json()
            if d["status"] == "done":
                break
            await asyncio.sleep(0.02)
    assert d["result"]["output"] == "final: Yes, mostly."
    actor_server.gateway.mock.handlers.pop("agent")


async def test_actor_never_serves_task_metadata():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=actor_server.app), base_url="http://a") as c:
        assert (await c.get("/readyz")).status_code == 200
        assert (await c.get("/metadata/v1alpha1/ax/task")).status_code == 404
