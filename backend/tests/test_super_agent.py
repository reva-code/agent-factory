from tests.conftest import wait_task


async def submit(client, text, **kw):
    r = await client.post("/api/tasks", json={"requirement": text, **kw})
    assert r.status_code == 202
    return await wait_task(client, r.json()["id"])


async def test_reuses_existing_agent(client, mock_models):
    t = await submit(client, "Analyze the sales data in sales.csv and report statistics")
    assert t["status"] == "completed", t
    assert t["analysis"]["mode"] == "single"
    [d] = t["decisions"]
    assert d["action"] == "reuse" and d["agent_id"] == "agt_data_analyst" and d["score"] >= 0.75
    assert d["candidates"] and all("similarity" in c for c in d["candidates"])
    assert t["plan"]["strategy"] == "single" and t["steps"][0]["agent_id"] == "agt_data_analyst"
    kinds = [m["meta"].get("kind") for m in t["messages"]]
    assert "analysis" in kinds and "decision" in kinds


async def test_creates_agent_then_reuses_it(client, mock_models):
    # First requirement: nothing in the repository translates -> the Super Agent creates an agent.
    t1 = await submit(client, "Translate this product description into French")
    assert t1["status"] == "completed", t1
    [d1] = t1["decisions"]
    assert d1["action"] == "create" and d1["score"] < 0.75
    created = (await client.get(f"/api/agents/{d1['agent_id']}")).json()
    assert created["created_by"] == "super_agent" and created["usage_count"] == 1
    events = (await client.get(f"/api/tasks/{t1['id']}/events")).json()
    assert any(e["type"] == "agent_created" for e in events)

    # Second, similar requirement: the agent created above is reused.
    t2 = await submit(client, "Translate our privacy policy into Spanish")
    [d2] = t2["decisions"]
    assert d2["action"] == "reuse" and d2["agent_id"] == d1["agent_id"], d2
    assert (await client.get(f"/api/agents/{d1['agent_id']}")).json()["usage_count"] == 2
    n_super = len((await client.get("/api/agents?created_by=super_agent")).json())
    assert n_super == 1


async def test_approval_gate(client, mock_models):
    r = await client.post("/api/tasks", json={"requirement": "Translate a menu into Italian", "require_approval": True})
    tid = r.json()["id"]
    t = await wait_task(client, tid)
    assert t["status"] == "awaiting_approval"
    assert t["approval"]["payload"]["new_agents"], "new agent should be proposed, not yet created"
    new_id = t["approval"]["payload"]["new_agents"][0]["agent_id"]
    assert (await client.get(f"/api/agents/{new_id}")).status_code == 404
    assert (await client.post(f"/api/tasks/{tid}/approve", json={"comment": "go"})).status_code == 200
    t = await wait_task(client, tid, approval_stops=False)
    assert t["status"] == "completed"
    assert (await client.get(f"/api/agents/{new_id}")).status_code == 200


async def test_reject(client, mock_models):
    r = await client.post("/api/tasks", json={"requirement": "Translate a poem into German", "require_approval": True})
    tid = r.json()["id"]
    await wait_task(client, tid)
    await client.post(f"/api/tasks/{tid}/reject", json={"comment": "not now"})
    t = await wait_task(client, tid, approval_stops=False)
    assert t["status"] == "rejected" and t["error"] == "not now"
    assert (await client.get("/api/agents?created_by=super_agent")).json() == []


async def test_rerun_and_history(client, mock_models):
    t = await submit(client, "Write a short report about tea")
    r = await client.post(f"/api/tasks/{t['id']}/rerun")
    t2 = await wait_task(client, r.json()["id"])
    assert t2["rerun_of"] == t["id"] and t2["requirement"] == t["requirement"]
    hist = (await client.get("/api/tasks?q=tea")).json()
    assert len(hist) == 2 and all(h["agent_ids"] for h in hist)


async def test_requirement_with_code_block(client, mock_models):
    t = await submit(client, "Run this python ```print(2**10)``` and explain the result")
    assert t["status"] == "completed", t
    assert t["decisions"][0]["agent_id"] == "agt_engineer"
    assert "1024" in t["output"]
