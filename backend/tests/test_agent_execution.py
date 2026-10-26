import json

from tests.conftest import wait_task


async def run(client, agent_id, text):
    r = await client.post(f"/api/agents/{agent_id}/run", json={"requirement": text})
    assert r.status_code == 202
    return await wait_task(client, r.json()["id"])


async def test_single_agent_uses_tool(client, mock_models):
    t = await run(client, "agt_engineer", "Run this python: ```print(6*7)```")
    assert t["status"] == "completed", t
    assert "42" in t["output"]
    assert [s["status"] for s in t["steps"]] == ["completed"]
    assert [(m["from_agent"], m["type"]) for m in t["messages"]] == [("user", "request"), ("agt_engineer", "response")]
    events = (await client.get(f"/api/tasks/{t['id']}/events")).json()
    types = [e["type"] for e in events]
    assert "tool_call" in types and "tool_result" in types and types[-1] == "task_end"
    assert t["tokens_in"] > 0
    agent = (await client.get("/api/agents/agt_engineer")).json()
    assert agent["usage_count"] == 1 and agent["success_rate"] == 1.0


async def test_sse_replays_finished_task(client, mock_models):
    t = await run(client, "agt_writer", "Write a haiku about queues")
    async with client.stream("GET", f"/api/tasks/{t['id']}/stream") as r:
        lines = [json.loads(l[5:]) async for l in r.aiter_lines() if l.startswith("data:")]
    assert lines[-1]["type"] == "task_end" and any(e["type"] == "message" for e in lines)


async def test_turn_guardrail(client, mock_models):
    s = {**mock_models, "max_turns": 1}
    await client.put("/api/settings", json=s)
    t = await run(client, "agt_engineer", "Run python ```print(1)```")
    assert t["status"] == "failed" and "guardrail[turns]" in t["error"]


async def test_loop_detection(client, mock_models, gateway):
    # An agent that keeps calling the same tool with the same args.
    gateway.mock.handlers["agent"] = lambda msgs, tools, hint: ("again", [("run_python", {"code": "print(1)"})])
    t = await run(client, "agt_engineer", "loop forever")
    assert t["status"] == "failed" and "guardrail[loop]" in t["error"]


async def test_tool_error_is_returned_to_model(client, mock_models, gateway):
    t = await run(client, "agt_writer", "Please read missing.txt")
    assert t["status"] == "completed"
    assert "not found" in t["output"]


async def test_retry_on_llm_error(client, mock_models, gateway):
    from app.llm.gateway import LLMError

    calls = {"n": 0}

    def flaky(msgs, tools, hint):
        calls["n"] += 1
        if calls["n"] == 1:
            raise LLMError("rate limited")
        return "ok after retry"

    gateway.mock.handlers["agent"] = flaky
    t = await run(client, "agt_writer", "anything")
    assert t["status"] == "completed" and t["output"] == "ok after retry"
    events = (await client.get(f"/api/tasks/{t['id']}/events")).json()
    assert any(e["type"] == "step_retry" for e in events)
