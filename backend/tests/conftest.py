import os

os.environ.setdefault("AF_EMBEDDINGS", "hash")
os.environ.setdefault("AF_WEB_SEARCH", "stub")
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")  # don't fetch LiteLLM's price list over the network
os.environ["AF_PLUGIN_SERVER"] = "false"  # don't bind :8443 in tests
os.environ["AF_LITELLM_PROXY_URL"] = ""  # tests never talk to a real proxy (see test_proxy_sync.py for a fake one)
os.environ["AF_LANGFUSE_ENV_FILE"] = ""  # tests never send traces to a real Langfuse (see test_langfuse_tracer.py)
os.environ["AF_AGENT_REPO"] = ""  # tests never push to the real GitHub agent repo (see test_github_sync.py for a local one)
for _k in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST"):
    os.environ.pop(_k, None)

import pytest
from httpx import ASGITransport, AsyncClient

from app import db
from app.config import config
from app.llm.embeddings import HashEmbedder, set_embedder
from app.llm.gateway import LLMGateway, set_gateway


@pytest.fixture
def gateway():
    g = LLMGateway()
    set_gateway(g)
    return g


@pytest.fixture
async def app_ctx(tmp_path, monkeypatch, gateway):
    monkeypatch.setattr(config, "data_dir", tmp_path)
    db.init_engine(f"sqlite+aiosqlite:///{tmp_path}/test.db")
    set_embedder(HashEmbedder())
    from app.main import create_app, lifespan

    app = create_app()
    async with lifespan(app):
        yield app
    await db.engine.dispose()
    db.engine = None


@pytest.fixture
async def client(app_ctx):
    async with AsyncClient(transport=ASGITransport(app=app_ctx), base_url="http://test") as c:
        yield c


@pytest.fixture
async def session(app_ctx):
    async with db.SessionLocal() as s:
        yield s


@pytest.fixture
async def mock_models(client):
    """Point every agent and the Super Agent at the deterministic mock LLM."""
    s = (await client.get("/api/settings")).json()
    s.update(default_model="mock/echo", orchestrator_model="mock/echo")
    await client.put("/api/settings", json=s)
    return s


async def wait_task(client, task_id, timeout=20.0, approval_stops=True):
    import asyncio

    stop = {"completed", "failed", "rejected", "cancelled", "blocked"} | ({"awaiting_approval"} if approval_stops else set())
    for _ in range(int(timeout / 0.05)):
        t = (await client.get(f"/api/tasks/{task_id}")).json()
        if t["status"] in stop:
            return t
        await asyncio.sleep(0.05)
    raise AssertionError(f"task {task_id} did not finish: {t['status']}")
