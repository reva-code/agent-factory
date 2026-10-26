import json
import os
import stat
import sys
from pathlib import Path

import pytest

from app.config import config
from app.llm import claude_code
from tests.conftest import wait_task


def test_render_prompt_transcript():
    msgs = [
        {"role": "system", "content": "You are X."},
        {"role": "user", "content": "do it"},
        {"role": "assistant", "content": "calling",
         "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "t", "arguments": '{"a": 1}'}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "42"},
    ]
    system, prompt = claude_code.render_prompt(msgs, [{"name": "t", "description": "d", "parameters": {}}])
    assert system.startswith("You are X.") and "<tool_call>" in system and "- t: d" in system
    assert '<tool_call>{"name": "t", "arguments": {"a": 1}}</tool_call>' in prompt
    assert '<tool_result call_id="c1" name="t">\n42\n</tool_result>' in prompt
    # a fresh conversation is passed through as-is
    assert claude_code.render_prompt(msgs[:2], None) == ("You are X.", "do it")


def test_parse_reply():
    text, calls = claude_code.parse_reply(
        'ok\n<tool_call>{"name": "a", "arguments": {"x": 1}}</tool_call>\n<tool_call>{"name": "b", "arguments": {}}</tool_call>'
        "\n<tool_result>invented</tool_result>"
    )
    assert text == "ok" and [(c[1], c[2]) for c in calls] == [("a", {"x": 1}), ("b", {})]
    _, [bad] = claude_code.parse_reply('<tool_call>{"name": "a", "arguments": </tool_call>')
    assert bad[1] == "a" and bad[3]
    assert claude_code.parse_reply("<assistant>final</assistant>") == ("final", [])


@pytest.fixture
def fake_claude(tmp_path, monkeypatch):
    exe = tmp_path / "claude"
    exe.write_text(f"#!/bin/sh\nexec {sys.executable} {Path(__file__).parent / 'fake_claude.py'} \"$@\"\n")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "calls.jsonl"
    monkeypatch.setattr(config, "claude_bin", str(exe))
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    return log


async def test_gateway_via_cli(gateway, fake_claude):
    r = await gateway.complete(model="claude-code/sonnet", messages=[{"role": "system", "content": "S"},
                                                                   {"role": "user", "content": "hello"}])
    assert r.content == "echo: hello" and r.usage.tokens_in == 120 and r.usage.tokens_out == 10
    call = json.loads(fake_claude.read_text().splitlines()[0])
    a = call["args"]
    assert a[a.index("--model") + 1] == "sonnet" and a[a.index("--tools") + 1] == ""
    assert "--no-session-persistence" in a and a[a.index("--effort") + 1] == "medium"


async def test_agent_tool_loop_via_cli(client, mock_models, fake_claude):
    await client.put("/api/settings", json={**mock_models, "default_model": "claude-code/opus"})
    r = await client.post("/api/agents/agt_engineer/run", json={"requirement": "Run some python please"})
    t = await wait_task(client, r.json()["id"])
    assert t["status"] == "completed", t
    assert "42" in t["output"] and t["output"].startswith("Done.")
    assert t["cost_usd"] > 0


async def test_cli_error_fails_step(client, mock_models, fake_claude):
    await client.put("/api/settings", json={**mock_models, "default_model": "claude-code/opus", "max_retries": 0})
    r = await client.post("/api/agents/agt_writer/run", json={"requirement": "FAIL please"})
    t = await wait_task(client, r.json()["id"])
    assert t["status"] == "failed" and "usage limit" in t["error"]


def test_auto_model(monkeypatch, fake_claude):
    from app.config import resolve_auto_model

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert resolve_auto_model() == "claude-code/opus"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    assert resolve_auto_model() == "anthropic/claude-opus-5-5"
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    monkeypatch.setattr(config, "claude_bin", "/nonexistent/claude")
    assert resolve_auto_model() == "mock/echo"


async def test_cli_calls_go_through_litellm(gateway, fake_claude, monkeypatch):
    import litellm

    seen = []
    real = litellm.acompletion

    async def spy(**kw):
        seen.append(kw["model"])
        return await real(**kw)

    monkeypatch.setattr(litellm, "acompletion", spy)
    r = await gateway.complete(model="claude-code/haiku", messages=[{"role": "user", "content": "hi"}],
                               tools=[{"name": "run_python", "description": "d", "parameters": {}}])
    assert seen == ["claude-code/haiku"] and r.content == "echo: hi" and r.usage.cost_usd == 0.001
