import json
import uuid

import httpx
import pytest

from app.config import config
from app.services.proxy_sync import proxy_sync


class FakeProxy:
    """In-memory stand-in for the LiteLLM Proxy's agent, skill and key APIs."""

    def __init__(self):
        self.agents: dict[str, dict] = {}  # agent_id -> record
        self.skills: dict[str, dict] = {}  # skill id -> {display_title, description, instructions, metadata, archive}
        self.keys: dict[str, dict] = {}  # key -> {agent_id, key_alias}
        self.plugins: dict[str, dict] = {}  # name -> plugin

    def handler(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        auth = request.headers["authorization"].removeprefix("Bearer ")
        if path == "/v1/models":  # key check
            ok = auth == config.litellm_proxy_key or auth in self.keys
            return httpx.Response(200 if ok else 401, json={"data": []})
        assert auth == config.litellm_proxy_key
        if path == "/key/generate":
            body = json.loads(request.content)
            if any(k["key_alias"] == body["key_alias"] for k in self.keys.values()):
                return httpx.Response(400, json={"error": "Unique key aliases across all keys are required"})
            key = f"sk-{uuid.uuid4().hex[:12]}"
            self.keys[key] = {"agent_id": body["agent_id"], "key_alias": body["key_alias"]}
            return httpx.Response(200, json={"key": key, "agent_id": body["agent_id"]})
        if path == "/key/delete":
            body = json.loads(request.content)
            for k in list(self.keys):
                if k in body.get("keys", []) or self.keys[k]["key_alias"] in body.get("key_aliases", []):
                    del self.keys[k]
            return httpx.Response(200, json={})
        if path.startswith("/claude-code/plugins"):
            name = path.removeprefix("/claude-code/plugins").strip("/")
            if method == "GET":
                return httpx.Response(200, json={"plugins": [{"name": n, **p} for n, p in self.plugins.items()]})
            if method == "POST":
                body = json.loads(request.content)
                if body["name"] in self.plugins:
                    return httpx.Response(409)
                assert body["source"]["url"].startswith("https://")
                self.plugins[body.pop("name")] = {**body, "enabled": True}
                return httpx.Response(200, json={"status": "success"})
            if method == "PUT":
                self.plugins[name] = {**json.loads(request.content), "enabled": True}
                return httpx.Response(200, json={"status": "success"})
            if method == "DELETE":
                self.plugins.pop(name, None)
                return httpx.Response(200, json={})
        if path.startswith("/v1/skills"):
            assert request.url.params["custom_llm_provider"] == "litellm_proxy"
            if method == "GET":
                return httpx.Response(200, json={"data": [{"id": i, "display_title": v["display_title"]}
                                                          for i, v in self.skills.items()]})
            if method == "DELETE":
                self.skills.pop(path.rsplit("/", 1)[-1], None)
                return httpx.Response(200, json={})
            fields, archive = _parse_multipart(request)
            sid = f"litellm_skill_{uuid.uuid4().hex[:8]}"
            self.skills[sid] = {**fields, "metadata": json.loads(fields["metadata"]), "archive": archive}
            return httpx.Response(200, json={"id": sid})
        if path == "/v1/agents" and method == "GET":
            return httpx.Response(200, json=list(self.agents.values()))
        if path == "/v1/agents" and method == "POST":
            rec = {**json.loads(request.content), "agent_id": str(uuid.uuid4())}
            self.agents[rec["agent_id"]] = rec
            return httpx.Response(200, json=rec)
        aid = path.rsplit("/", 1)[-1]
        if method == "PUT":
            self.agents[aid] = {**json.loads(request.content), "agent_id": aid}
            return httpx.Response(200, json=self.agents[aid])
        if method == "DELETE":
            self.agents.pop(aid)
            return httpx.Response(200, json={})
        return httpx.Response(404)

    def by_name(self) -> dict[str, dict]:
        return {a["agent_name"]: a for a in self.agents.values()}

    def skill_by_local_id(self) -> dict[str, dict]:
        return {v["metadata"]["af_skill_id"]: v for v in self.skills.values()}

    def key_for(self, agent_name: str) -> list[str]:
        proxy_id = self.by_name()[agent_name]["agent_id"]
        return [k for k, v in self.keys.items() if v["agent_id"] == proxy_id]


def _parse_multipart(request: httpx.Request) -> tuple[dict[str, str], bytes]:
    from email.parser import BytesParser
    from email.policy import default

    raw = b"Content-Type: " + request.headers["content-type"].encode() + b"\r\n\r\n" + request.content
    fields, archive = {}, b""
    for part in BytesParser(policy=default).parsebytes(raw).iter_parts():
        name = part.get_param("name", header="content-disposition")
        if part.get_filename():
            archive = part.get_payload(decode=True)
        else:
            fields[name] = part.get_content().strip()
    return fields, archive


@pytest.fixture
def fake_proxy(monkeypatch):
    fake = FakeProxy()
    monkeypatch.setattr(config, "litellm_proxy_url", "http://proxy.test")
    monkeypatch.setattr(proxy_sync, "transport", httpx.MockTransport(fake.handler))
    yield fake
    proxy_sync.transport = None


async def test_agents_are_published_and_kept_in_sync(client, fake_proxy):
    # someone else's agent on the proxy is left alone; a stale one of ours is removed
    fake_proxy.agents["x"] = {"agent_id": "x", "agent_name": "external-bot", "agent_card_params": {}}
    fake_proxy.agents["y"] = {"agent_id": "y", "agent_name": "agt_gone", "agent_card_params": {}}
    r = (await client.post("/api/proxy/sync")).json()
    assert r["enabled"] and r["last_error"] is None
    names = fake_proxy.by_name()
    assert "external-bot" in names and "agt_gone" not in names
    card = names["agt_researcher"]["agent_card_params"]
    assert card["name"] == "Research Analyst" and {s["id"] for s in card["skills"]} >= {"web_search"}
    assert card["url"].endswith("/a2a/agt_researcher")  # the proxy forwards A2A calls here

    # every agent has its own key (the proxy shows it as "Active")
    assert len(fake_proxy.key_for("agt_researcher")) == 1
    assert (await client.get("/api/proxy")).json()["agent_keys"] == 6

    # create -> published automatically
    a = (await client.post("/api/agents", json={"name": "Translator", "role": "Translates text",
                                                "skills": [{"skill_id": "summarize"}]})).json()
    await proxy_sync.drain()
    assert fake_proxy.by_name()[a["id"]]["agent_card_params"]["version"] == "1"

    # edit -> card updated in place (same proxy agent id)
    before = fake_proxy.by_name()[a["id"]]["agent_id"]
    await client.put(f"/api/agents/{a['id']}", json={"name": "Translator", "role": "Translates legal text",
                                                     "skills": [{"skill_id": "summarize"}]})
    await proxy_sync.drain()
    rec = fake_proxy.by_name()[a["id"]]
    assert rec["agent_id"] == before and rec["agent_card_params"]["version"] == "2"
    assert rec["agent_card_params"]["description"] == "Translates legal text"

    # delete -> card and key removed
    await client.delete(f"/api/agents/{a['id']}")
    await proxy_sync.drain()
    assert a["id"] not in fake_proxy.by_name()
    assert not any(v["key_alias"] == f"agent-factory/{a['id']}" for v in fake_proxy.keys.values())

    # a key the proxy lost is re-issued on the next sync
    lost = fake_proxy.key_for("agt_writer")[0]
    del fake_proxy.keys[lost]
    await client.post("/api/proxy/sync")
    [new] = fake_proxy.key_for("agt_writer")
    assert new != lost and await proxy_sync.agent_key("agt_writer") == new


async def test_skills_are_published_and_versioned(client, fake_proxy):
    import io
    import zipfile

    await client.post("/api/proxy/sync")
    skills = fake_proxy.skill_by_local_id()
    assert {"web_search", "run_python", "critique"} <= set(skills)
    ws = skills["web_search"]
    assert ws["display_title"] == "Web Search" and ws["metadata"]["af_version"] == 1
    md = zipfile.ZipFile(io.BytesIO(ws["archive"])).read("web-search/SKILL.md").decode()
    assert md.startswith("---\nname: web-search\n") and '"name": "web_search"' in md  # tool definition included

    # editing a skill replaces the proxy entry with the new version
    old_ids = set(fake_proxy.skills)
    body = (await client.get("/api/skills/critique")).json()
    await client.put("/api/skills/critique", json={**body, "instructions": "Be brief.", "change_note": "shorter"})
    await proxy_sync.drain()
    crit = fake_proxy.skill_by_local_id()["critique"]
    assert crit["metadata"]["af_version"] == 2 and "Be brief." in crit["instructions"]
    assert len(fake_proxy.skills) == len(old_ids)  # replaced, not duplicated

    # unchanged skills are not re-uploaded on the next sync
    before = set(fake_proxy.skills)
    await client.post("/api/proxy/sync")
    assert set(fake_proxy.skills) == before

    # deleting a skill removes it from the proxy
    await client.delete("/api/skills/critique")
    await proxy_sync.drain()
    assert "critique" not in fake_proxy.skill_by_local_id()


async def test_agent_calls_use_the_agents_own_key(client, fake_proxy, gateway, monkeypatch):
    import litellm

    await client.post("/api/proxy/sync")
    seen = []

    async def fake_acompletion(**kw):
        seen.append((kw["api_key"], kw["extra_body"]["metadata"]["tags"]))
        resp = litellm.ModelResponse()
        resp.choices[0].message.content = "done"
        resp.usage = litellm.Usage(prompt_tokens=1, completion_tokens=1, total_tokens=2)
        return resp

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    s = (await client.get("/api/settings")).json()
    s["guards"] = {k: {**v, "enabled": False} for k, v in s["guards"].items()}
    await client.put("/api/settings", json={**s, "default_model": "claude-code/opus"})
    from tests.conftest import wait_task

    r = await client.post("/api/agents/agt_writer/run", json={"requirement": "Write one line about tea"})
    t = await wait_task(client, r.json()["id"])
    assert t["status"] == "completed", t
    [writer_key] = fake_proxy.key_for("agt_writer")
    key, tags = seen[0]
    assert key == writer_key and "agent:agt_writer" in tags and "purpose:agent" in tags


async def test_agent_created_by_super_agent_is_published(client, mock_models, fake_proxy):
    from tests.conftest import wait_task

    r = await client.post("/api/tasks", json={"requirement": "Translate this product description into French"})
    t = await wait_task(client, r.json()["id"])
    [d] = t["decisions"]
    assert d["action"] == "create"
    await proxy_sync.drain()
    assert d["agent_id"] in fake_proxy.by_name()


async def test_unreachable_proxy_does_not_break_agents(client, monkeypatch):
    def down(request):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(config, "litellm_proxy_url", "http://proxy.test")
    monkeypatch.setattr(proxy_sync, "transport", httpx.MockTransport(down))
    r = await client.post("/api/agents", json={"name": "X", "role": "y"})
    assert r.status_code == 201
    await proxy_sync.drain()
    assert "ConnectError" in (await proxy_sync.status())["last_error"]
    proxy_sync.transport = None


async def test_model_calls_go_through_proxy_when_configured(gateway, monkeypatch):
    import litellm

    seen = {}

    async def fake_acompletion(**kw):
        seen.update(kw)
        resp = litellm.ModelResponse()
        resp.choices[0].message.content = "ok"
        resp.usage = litellm.Usage(prompt_tokens=3, completion_tokens=1, total_tokens=4)
        resp._hidden_params["additional_headers"] = {"llm_provider-x-litellm-response-cost": "0.0042"}
        return resp

    monkeypatch.setattr(config, "litellm_proxy_url", "http://proxy.test")
    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    r = await gateway.complete(model="claude-code/opus", messages=[{"role": "user", "content": "hi"}],
                               reasoning_effort="low", purpose="agent")
    assert seen["model"] == "litellm_proxy/claude-code/opus" and seen["api_base"] == "http://proxy.test"
    assert seen["api_key"] == config.litellm_proxy_key
    assert seen["extra_body"] == {"metadata": {"tags": ["purpose:agent"]}, "effort": "low"}
    assert r.content == "ok" and r.usage.cost_usd == 0.0042


async def test_model_calls_stay_direct_when_proxy_models_is_off(gateway, monkeypatch):
    import litellm

    seen = {}

    async def fake_acompletion(**kw):
        seen.update(kw)
        resp = litellm.ModelResponse()
        resp.choices[0].message.content = "ok"
        resp.usage = litellm.Usage(prompt_tokens=3, completion_tokens=1, total_tokens=4)
        return resp

    monkeypatch.setattr(config, "litellm_proxy_url", "http://proxy.test")
    monkeypatch.setattr(config, "litellm_proxy_models", False)
    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    await gateway.complete(model="claude-code/opus", messages=[{"role": "user", "content": "hi"}], purpose="agent")
    assert seen["model"] == "claude-code/opus" and "api_base" not in seen


async def test_agent_card_points_at_the_hub_once_published(client, fake_proxy, monkeypatch):
    card_url = "/a2a/agt_researcher/.well-known/agent-card.json"
    assert (await client.get(card_url)).json()["url"].endswith(":8000/a2a/agt_researcher")  # not published yet

    await client.post("/api/proxy/sync")
    proxy_id = fake_proxy.by_name()["agt_researcher"]["agent_id"]
    assert (await client.get(card_url)).json()["url"] == f"http://proxy.test/a2a/{proxy_id}"
    # the proxy's own record still forwards to this backend
    assert fake_proxy.by_name()["agt_researcher"]["agent_card_params"]["url"].endswith(":8000/a2a/agt_researcher")

    monkeypatch.setattr(config, "a2a_hub_url", "https://aihub.example/")
    assert (await client.get(card_url)).json()["url"] == f"https://aihub.example/a2a/{proxy_id}"


async def test_skills_are_published_as_claude_code_plugins(client, fake_proxy, monkeypatch):
    import io
    import zipfile

    from httpx import ASGITransport, AsyncClient

    from app import plugin_server
    from app.services.skill_packages import sha256

    monkeypatch.setattr(plugin_server, "available", lambda: True)
    await client.post("/api/proxy/sync")
    assert {"af-web-search", "af-run-python", "af-critique"} <= set(fake_proxy.plugins)
    p = fake_proxy.plugins["af-web-search"]
    assert p["version"] == "1.0.0" and p["category"] == "Agent Factory"
    assert p["source"]["url"] == "https://localhost:8443/plugins/web_search.zip"

    # the served archive is a Claude Code plugin whose bytes match the registered sha256
    async with AsyncClient(transport=ASGITransport(app=plugin_server.plugin_app), base_url="https://x") as dl:
        r = await dl.get("/plugins/web_search.zip")
    assert r.status_code == 200 and sha256(r.content) == p["source"]["sha256"]
    z = zipfile.ZipFile(io.BytesIO(r.content))
    assert set(z.namelist()) == {".claude-plugin/plugin.json", "skills/web-search/SKILL.md"}
    assert json.loads(z.read(".claude-plugin/plugin.json"))["name"] == "af-web-search"

    # a new skill version updates the plugin; deleting the skill removes it
    body = (await client.get("/api/skills/critique")).json()
    await client.put("/api/skills/critique", json={**body, "instructions": "Be brief."})
    await proxy_sync.drain()
    assert fake_proxy.plugins["af-critique"]["version"] == "2.0.0"
    await client.delete("/api/skills/critique")
    await proxy_sync.drain()
    assert "af-critique" not in fake_proxy.plugins
    assert (await client.get("/api/proxy")).json()["plugins_published"] == 7
