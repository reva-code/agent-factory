async def test_seeded_skills_and_agents(client):
    skills = (await client.get("/api/skills")).json()
    assert {s["id"] for s in skills} >= {"web_search", "summarize", "write_code", "run_python", "read_file",
                                          "write_file", "data_analysis", "critique"}
    agents = (await client.get("/api/agents")).json()
    assert len(agents) == 6  # 5 starters + the Repo Engineer (AX runtime)
    assert next(a for a in agents if a["id"] == "agt_repo_engineer")["runtime"] == "ax"
    assert all(a["version"] == 1 and a["skills"] for a in agents)
    critique = next(s for s in skills if s["id"] == "critique")
    assert critique["used_by"] == 1


async def test_skill_crud_and_versioning(client):
    body = {"name": "Translate", "description": "Translate text between languages", "tags": ["language"],
            "instructions": "Translate faithfully."}
    r = await client.post("/api/skills", json={**body, "id": "translate"})
    assert r.status_code == 201 and r.json()["version"] == 1
    assert (await client.post("/api/skills", json={**body, "id": "translate"})).status_code == 409

    r = await client.put("/api/skills/translate", json={**body, "instructions": "Translate; keep tone.", "change_note": "tone"})
    assert r.json()["version"] == 2 and r.json()["latest_version"] == 2
    versions = (await client.get("/api/skills/translate/versions")).json()
    assert [v["version"] for v in versions] == [2, 1]
    assert (await client.get("/api/skills/translate?version=1")).json()["instructions"] == "Translate faithfully."

    bad = {**body, "tool_impl": "nope", "tool": {"name": "x", "description": "x"}}
    assert (await client.post("/api/skills", json=bad)).status_code == 422

    assert (await client.delete("/api/skills/translate")).status_code == 204
    assert (await client.get("/api/skills/translate")).status_code == 404


async def test_agent_crud_pins_skill_versions(client):
    await client.post("/api/skills", json={"id": "translate", "name": "Translate", "instructions": "v1"})
    r = await client.post("/api/agents", json={"name": "Translator", "role": "Translates documents",
                                               "skills": [{"skill_id": "translate"}], "tags": ["language"]})
    assert r.status_code == 201
    agent = r.json()
    assert agent["skills"][0]["version"] == 1 and agent["created_by"] == "user"

    # Editing the skill does not move the agent's pin...
    await client.put("/api/skills/translate", json={"name": "Translate", "instructions": "v2"})
    a = (await client.get(f"/api/agents/{agent['id']}")).json()
    assert a["skills"][0] == {"skill_id": "translate", "version": 1, "name": "Translate", "latest_version": 2}

    # ...until the agent is updated (new agent version).
    r = await client.put(f"/api/agents/{agent['id']}", json={"name": "Translator", "role": "Translates documents",
                                                             "skills": [{"skill_id": "translate"}], "change_note": "bump"})
    assert r.json()["version"] == 2 and r.json()["skills"][0]["version"] == 2
    assert [v["version"] for v in (await client.get(f"/api/agents/{agent['id']}/versions")).json()] == [2, 1]
    assert (await client.get(f"/api/agents/{agent['id']}?version=1")).json()["skills"][0]["version"] == 1

    clone = (await client.post(f"/api/agents/{agent['id']}/clone", json={"name": "Translator FR"})).json()
    assert clone["parent_id"] == agent["id"] and clone["version"] == 1 and clone["name"] == "Translator FR"

    assert (await client.post("/api/agents", json={"name": "X", "skills": [{"skill_id": "missing"}]})).status_code == 422
    assert (await client.delete(f"/api/agents/{agent['id']}")).status_code == 204
    assert (await client.get(f"/api/agents/{agent['id']}")).status_code == 404


async def test_agent_search_ranks_by_capability(client):
    r = (await client.post("/api/agents/search", json={"query": "analyze csv data statistics", "top_k": 3})).json()
    assert r[0]["agent"]["id"] == "agt_data_analyst"
    r = (await client.post("/api/agents/search", json={"query": "review and critique this document for quality"})).json()
    assert r[0]["agent"]["id"] == "agt_reviewer"


async def test_settings_roundtrip(client):
    s = (await client.get("/api/settings")).json()
    assert s["match_threshold"] == 0.75 and s["default_model"] in s["available_models"]
    s["match_threshold"] = 0.6
    assert (await client.put("/api/settings", json=s)).json()["match_threshold"] == 0.6
    assert (await client.get("/api/settings")).json()["match_threshold"] == 0.6
    m = (await client.get("/api/models")).json()
    assert "mock/echo" in m["models"]
