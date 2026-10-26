import pytest

from app.llm.gateway import extract_json
from app.skills.builtin import ToolContext, analyze_csv, read_file, run_python, write_file


def test_extract_json():
    assert extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json('Sure! {"a": {"b": 2}} done') == {"a": {"b": 2}}
    # code fences inside string values are not wrappers
    assert extract_json('{"d": "run ```print(1)``` now"}') == {"d": "run ```print(1)``` now"}
    assert extract_json('Here:\n```json\n{"d": "x ```y``` z"}\n```') == {"d": "x ```y``` z"}
    with pytest.raises(ValueError):
        extract_json("no json here")


async def test_mock_gateway_tool_call(gateway):
    tools = [{"name": "run_python", "description": "", "parameters": {}}]
    r = await gateway.complete(model="mock/echo", messages=[{"role": "user", "content": "run python ```print(1)```"}], tools=tools)
    assert r.tool_calls and r.tool_calls[0].name == "run_python" and r.tool_calls[0].arguments["code"] == "print(1)"


@pytest.fixture
def ctx(tmp_path):
    return ToolContext(task_id="t", agent_id="a", workspace=tmp_path / "ws")


async def test_run_python_sandbox(ctx):
    out = await run_python({"code": "import os\nprint(6*7)\nprint(sorted(os.environ))"}, ctx)
    assert "exit_code: 0" in out and "42" in out and "ANTHROPIC_API_KEY" not in out
    out = await run_python({"code": "while True: pass", "timeout_s": 1}, ctx)
    assert "timed out" in out or "exit_code: -" in out


async def test_file_tools_are_confined(ctx):
    assert "Wrote" in await write_file({"path": "sub/r.md", "content": "hello"}, ctx)
    assert await read_file({"path": "sub/r.md"}, ctx) == "hello"
    with pytest.raises(ValueError):
        await write_file({"path": "../escape.txt", "content": "x"}, ctx)
    with pytest.raises((ValueError, FileNotFoundError)):
        await read_file({"path": "../../etc/passwd"}, ctx)


async def test_analyze_csv(ctx):
    out = await analyze_csv({"csv_text": "city,sales\nA,10\nB,30\nA,20\n"}, ctx)
    assert "rows: 3" in out and "mean=20" in out and "unique=2" in out
