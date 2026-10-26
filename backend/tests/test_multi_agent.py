import json

from tests.conftest import wait_task


async def submit(client, text, **kw):
    r = await client.post("/api/tasks", json={"requirement": text, **kw})
    return await wait_task(client, r.json()["id"])


async def test_research_write_review_is_multi_agent(client, mock_models):
    t = await submit(client, "Research the history of tea, then write a report and review it")
    assert t["status"] == "completed", t
    assert t["analysis"]["mode"] == "multi"
    assert t["plan"]["strategy"] == "sequential"
    assert [s["agent_id"] for s in t["steps"]] == ["agt_researcher", "agt_writer", "agt_reviewer"]
    assert all(s["status"] == "completed" for s in t["steps"])
    # the writer saw the researcher's output as context; final answer is synthesized
    assert t["output"].startswith("[mock final answer]")
    senders = {m["from_agent"] for m in t["messages"]}
    assert {"super_agent", "agt_researcher", "agt_writer", "agt_reviewer"} <= senders


async def test_parallel_plan(client, mock_models, gateway):
    gateway.mock.handlers["analyze"] = lambda m, t, h: json.dumps({
        "summary": "two independent parts", "mode": "multi", "capabilities": ["research", "data analysis"],
        "reasoning": "independent", "subtasks": [
            {"id": "a", "description": "research tea", "capabilities": ["research"], "depends_on": []},
            {"id": "b", "description": "analyze data.csv", "capabilities": ["data analysis"], "depends_on": []}]})
    t = await submit(client, "two things")
    assert t["plan"]["strategy"] == "parallel" and t["status"] == "completed"
    assert {s["agent_id"] for s in t["steps"]} == {"agt_researcher", "agt_data_analyst"}


async def test_failed_step_skips_dependants(client, mock_models, gateway):
    def agent(msgs, tools, hint):
        if hint["agent_id"] == "agt_researcher":
            from app.llm.gateway import LLMError
            raise LLMError("provider down")
        return "ok"

    gateway.mock.handlers["agent"] = agent
    t = await submit(client, "Research tea, then write a report")
    assert t["status"] == "failed"
    assert [s["status"] for s in t["steps"]] == ["failed", "skipped"]
    assert "t2" in t["error"]


def _asker(target):
    """Mock: the writer asks `target` a question once, then answers with the reply."""
    def agent(msgs, tools, hint):
        names = {x["name"] for x in tools}
        if msgs[-1]["role"] == "tool":
            return "final: " + msgs[-1]["content"]
        if hint["agent_id"] == "agt_writer" and "ask_agent" in names:
            return "asking", [("ask_agent", {"agent_id": target, "question": "Is tea healthy?"})]
        if hint["agent_id"] == "agt_reviewer" and "ask_agent" in names:
            return "asking back", [("ask_agent", {"agent_id": "agt_writer", "question": "why?"})]
        return f"answer from {hint['agent_id']}"
    return agent


async def test_agent_asks_another_agent(client, mock_models, gateway):
    gateway.mock.handlers["agent"] = _asker("agt_researcher")
    t = await submit(client, "Write a short report about tea")
    assert t["status"] == "completed", t
    nested = [s for s in t["steps"] if s["parent_step_id"]]
    assert len(nested) == 1 and nested[0]["agent_id"] == "agt_researcher" and nested[0]["depth"] == 1
    pairs = [(m["from_agent"], m["to_agent"], m["type"]) for m in t["messages"]]
    assert ("agt_writer", "agt_researcher", "request") in pairs
    assert ("agt_researcher", "agt_writer", "response") in pairs
    assert "answer from agt_researcher" in t["output"]


async def test_delegation_cycle_is_refused(client, mock_models, gateway):
    gateway.mock.handlers["agent"] = _asker("agt_reviewer")  # writer -> reviewer -> writer (cycle)
    t = await submit(client, "Write a short report about tea")
    assert t["status"] == "completed"
    events = (await client.get(f"/api/tasks/{t['id']}/events")).json()
    g = [e for e in events if e["type"] == "guardrail"]
    assert g and g[0]["data"]["kind"] == "loop" and "cycle" in g[0]["data"]["message"]


async def test_max_depth_zero_disables_delegation(client, mock_models, gateway):
    await client.put("/api/settings", json={**mock_models, "max_depth": 0})
    seen = {}

    def agent(msgs, tools, hint):
        seen[hint["agent_id"]] = {x["name"] for x in tools}
        return "done"

    gateway.mock.handlers["agent"] = agent
    await submit(client, "Write a short report about tea")
    assert "ask_agent" not in seen["agt_writer"] and "delegate_to_agent" not in seen["agt_writer"]


async def test_cancel(client, mock_models, gateway):
    import asyncio

    def agent(msgs, tools, hint):
        return "x", [("run_python", {"code": "import time; time.sleep(3)"})]

    gateway.mock.handlers["agent"] = agent
    r = await client.post("/api/tasks", json={"requirement": "Run python code that sleeps"})
    tid = r.json()["id"]
    for _ in range(100):
        if (await client.get(f"/api/tasks/{tid}")).json()["status"] == "running":
            break
        await asyncio.sleep(0.05)
    assert (await client.post(f"/api/tasks/{tid}/cancel")).status_code == 200
    t = await wait_task(client, tid)
    assert t["status"] == "cancelled"


async def test_token_budget(client, mock_models):
    await client.put("/api/settings", json={**mock_models, "max_tokens": 1000})
    t = await submit(client, "Research the history of tea, then write a report and review it")
    assert t["status"] == "failed" and "guardrail[budget]" in t["error"]
