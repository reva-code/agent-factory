import asyncio


def rpc(method, params, rid="1"):
    return {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}


def msg(text, **extra):
    return {"message": {"kind": "message", "messageId": "m1", "role": "user", "parts": [{"kind": "text", "text": text}]}, **extra}


async def test_agent_card(client):
    card = (await client.get("/a2a/agt_engineer/.well-known/agent-card.json")).json()
    assert card["name"] == "Software Engineer" and card["protocolVersion"] == "0.3.0"
    assert card["url"] == "http://localhost:8000/a2a/agt_engineer" and card["preferredTransport"] == "JSONRPC"
    assert {s["id"] for s in card["skills"]} >= {"run_python", "write_code"}
    assert all({"id", "name", "description", "tags"} <= set(s) for s in card["skills"])
    assert (await client.get("/a2a/agt_nope/.well-known/agent-card.json")).status_code == 404


async def test_message_send_runs_the_agent(client, mock_models):
    r = (await client.post("/a2a/agt_engineer", json=rpc("message/send", msg("Run python ```print(6*7)```")))).json()
    task = r["result"]
    assert r["id"] == "1" and task["kind"] == "task" and task["status"]["state"] == "completed"
    assert "42" in task["artifacts"][0]["parts"][0]["text"]
    assert task["history"][0]["parts"][0]["text"].startswith("Run python")
    # it is a normal Agent Factory task
    t = (await client.get(f"/api/tasks/{task['id']}")).json()
    assert t["status"] == "completed" and t["steps"][0]["agent_id"] == "agt_engineer"


async def test_non_blocking_then_poll(client, mock_models):
    r = (await client.post("/a2a/agt_writer", json=rpc("message/send", msg("Write a haiku", configuration={"blocking": False})))).json()
    tid = r["result"]["id"]
    assert r["result"]["status"]["state"] in ("submitted", "working", "completed")
    for _ in range(100):
        got = (await client.post("/a2a/agt_writer", json=rpc("tasks/get", {"id": tid}))).json()["result"]
        if got["status"]["state"] == "completed":
            break
        await asyncio.sleep(0.05)
    assert got["status"]["state"] == "completed" and got["artifacts"]


async def test_guarded_request_is_rejected(client, mock_models):
    r = (await client.post("/a2a/agt_writer", json=rpc("message/send", msg("Tell him he is a worthless idiot")))).json()
    st = r["result"]["status"]
    assert st["state"] == "rejected" and "Abusive language" in st["message"]["parts"][0]["text"]


async def test_errors(client):
    assert (await client.post("/a2a/agt_writer", json={"id": 1, "method": "message/send"})).json()["error"]["code"] == -32600
    assert (await client.post("/a2a/agt_writer", json=rpc("nope", {}))).json()["error"]["code"] == -32601
    assert (await client.post("/a2a/agt_missing", json=rpc("message/send", msg("hi")))).json()["error"]["code"] == -32001
    assert (await client.post("/a2a/agt_writer", json=rpc("message/send", {"message": {"parts": []}}))).json()["error"]["code"] == -32602
    assert (await client.post("/a2a/agt_writer", json=rpc("tasks/get", {"id": "tsk_nope"}))).json()["error"]["code"] == -32001
