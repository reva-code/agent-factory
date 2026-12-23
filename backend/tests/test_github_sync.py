import json
import subprocess

import pytest

from app.config import config
from app.services.github_sync import github_sync


@pytest.fixture
def agent_repo(monkeypatch, tmp_path):
    """A local bare repository standing in for GitHub; returns a function that clones its current state."""
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--quiet", "--bare", "-b", "main", str(bare)], check=True)
    monkeypatch.setattr(config, "agent_repo", "me/agent-hub")
    monkeypatch.setattr(github_sync, "remote", str(bare))

    def checkout():
        dest = tmp_path / "check"
        subprocess.run(["rm", "-rf", str(dest)], check=True)
        subprocess.run(["git", "clone", "--quiet", str(bare), str(dest)], check=True)
        return dest

    yield checkout
    github_sync.remote = None


async def test_agents_are_published_as_claude_code_plugins(client, agent_repo):
    r = (await client.post("/api/github/sync")).json()
    assert r["enabled"] and r["last_error"] is None and r["repo"] == "https://github.com/me/agent-hub"
    repo = agent_repo()

    market = json.loads((repo / ".claude-plugin/marketplace.json").read_text())
    assert market["name"] == "agent-hub"
    plugin = next(p for p in market["plugins"] if p["name"] == "researcher")
    assert plugin["source"] == "./plugins/researcher"

    base = repo / "plugins/researcher"
    assert json.loads((base / ".claude-plugin/plugin.json").read_text())["name"] == "researcher"
    md = (base / "agents/researcher.md").read_text()
    assert md.startswith("---\nname: researcher\n") and "WebSearch" in md
    assert (base / "skills/web-search/SKILL.md").exists()
    card = json.loads((base / "agent-card.json").read_text())
    assert card["name"] == "Research Analyst"
    assert card["documentationUrl"] == "https://github.com/me/agent-hub/tree/main/plugins/researcher"
    assert "/plugin marketplace add me/agent-hub" in (repo / "README.md").read_text()

    # the live card links to the repo too
    live = (await client.get("/a2a/agt_researcher/.well-known/agent-card.json")).json()
    assert live["documentationUrl"] == card["documentationUrl"]


async def test_changes_are_committed_automatically(client, agent_repo):
    await client.post("/api/github/sync")
    a = (await client.post("/api/agents", json={"name": "Legal Translator", "role": "Translates legal text"})).json()
    await github_sync.drain()
    slug = f"legal-translator-{a['id'].removeprefix('agt_')[:4]}"
    repo = agent_repo()
    assert (repo / f"plugins/{slug}/agents/{slug}.md").exists()
    log = subprocess.run(["git", "-C", str(repo), "log", "--format=%s"], capture_output=True, text=True).stdout
    assert f"Update {a['id']}" in log

    # nothing changed -> no new commit
    before = log.count("\n")
    await github_sync.sync()
    log = subprocess.run(["git", "-C", str(agent_repo()), "log", "--format=%s"], capture_output=True, text=True).stdout
    assert log.count("\n") == before

    await client.delete(f"/api/agents/{a['id']}")
    await github_sync.drain()
    assert not (agent_repo() / f"plugins/{slug}").exists()


async def test_ai_hub_lists_the_github_copy(client, agent_repo, monkeypatch):
    from tests.test_proxy_sync import FakeProxy
    import httpx
    from app.services.proxy_sync import proxy_sync

    fake = FakeProxy()
    monkeypatch.setattr(config, "litellm_proxy_url", "http://proxy.test")
    monkeypatch.setattr(proxy_sync, "transport", httpx.MockTransport(fake.handler))
    try:
        await client.post("/api/proxy/sync")
        github = "https://github.com/me/agent-hub/tree/main/plugins/researcher"
        assert fake.by_name()["agt_researcher"]["agent_card_params"]["url"] == github
        live = (await client.get("/a2a/agt_researcher/.well-known/agent-card.json")).json()
        assert live["url"].endswith(":8000/a2a/agt_researcher")  # the hub can't forward calls, so not the hub
        await client.post("/api/github/sync")
        assert json.loads((agent_repo() / "plugins/researcher/agent-card.json").read_text())["url"] == github
    finally:
        proxy_sync.transport = None


async def test_off_by_default(client):
    r = (await client.post("/api/github/sync")).json()
    assert not r["enabled"] and "AF_AGENT_REPO" in r["detail"]
