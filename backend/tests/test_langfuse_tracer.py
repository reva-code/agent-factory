"""Langfuse tracing: a task becomes one trace (task → analysis → decision → plan → steps → …), exported through an
in-memory OpenTelemetry exporter so no Langfuse server is needed."""

import uuid

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.observability import langfuse_tracer
from tests.conftest import wait_task


@pytest.fixture
def spans(monkeypatch):
    from langfuse import Langfuse

    exporter = InMemorySpanExporter()
    pk = f"pk-test-{uuid.uuid4().hex}"  # the SDK keeps one client per public key; a fresh key gets this exporter
    t = langfuse_tracer.LangfuseTracer()
    t._settings = {"LANGFUSE_PUBLIC_KEY": pk, "LANGFUSE_SECRET_KEY": "sk-test", "LANGFUSE_HOST": "http://lf.invalid"}
    t._client = Langfuse(public_key=pk, secret_key="sk-test", host="http://lf.invalid",
                         span_exporter=exporter, tracer_provider=TracerProvider(), flush_at=1)  # fmt: skip
    monkeypatch.setattr(langfuse_tracer, "tracer", t)
    yield t, exporter
    t._client.shutdown()


def by_name(exporter):
    return {s.name: s for s in exporter.get_finished_spans()}


async def test_task_becomes_one_trace(client, mock_models, spans):
    t, exporter = spans
    r = await client.post("/api/tasks", json={"requirement": "Analyze the sales data in sales.csv and report statistics"})
    task = await wait_task(client, r.json()["id"])
    assert task["status"] == "completed", task
    await t._queue.join()
    t._client.flush()

    got = by_name(exporter)
    step = next(n for n in got if n.startswith("step "))
    match = next(n for n in got if n.startswith("match · "))
    for name in ("task", "analysis", "plan", step, match):
        assert name in got, (name, sorted(got))
    root = got["task"]
    assert all(s.context.trace_id == root.context.trace_id for s in got.values())  # one trace
    assert got[step].parent.span_id == root.context.span_id  # steps hang off the task
    assert "Data Analyst" in step
    assert root.attributes["langfuse.trace.name"].startswith("Analyze the sales data")
    assert "status:completed" in root.attributes["langfuse.trace.tags"]
    assert "report statistics" in root.attributes["langfuse.observation.input"]  # the requirement, in full


async def test_model_calls_become_generations(client, mock_models, spans):
    t, exporter = spans
    r = await client.post("/api/tasks", json={"requirement": "Analyze the sales data in sales.csv and report statistics"})
    task_id = r.json()["id"]
    await wait_task(client, task_id)
    t.on_generation(task_id=task_id, name="synthesize", model="claude-code/opus",
                    messages=[{"role": "user", "content": "Write the final answer"}], output="The answer",
                    tokens_in=12, tokens_out=3, cost_usd=0.001)  # fmt: skip
    await t._queue.join()
    t._client.flush()

    gen = by_name(exporter)["synthesize"]
    a = gen.attributes
    assert a["langfuse.observation.type"] == "generation"
    assert a["langfuse.observation.model.name"] == "claude-code/opus"
    assert "Write the final answer" in a["langfuse.observation.input"] and "The answer" in a["langfuse.observation.output"]


async def test_trace_url_endpoint(client, spans):
    t, _ = spans
    r = (await client.get("/api/tasks/tsk_abc/trace")).json()
    assert r["enabled"] and r["url"] == f"http://lf.invalid/project/agent-factory/traces/{t.trace_id('tsk_abc')}"


async def test_off_without_keys(client):
    r = (await client.get("/api/tasks/tsk_abc/trace")).json()
    assert r == {"enabled": False, "url": None}
