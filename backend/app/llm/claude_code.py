"""`claude-code/<model>` LiteLLM custom provider: runs model calls through the Claude Code CLI (`claude -p`).

Registered in litellm.custom_provider_map, so these calls go through litellm.acompletion like every other model.

This lets the platform run on a Claude subscription (Pro/Max) instead of an API key: the CLI authenticates with the
user's login (or CLAUDE_CODE_OAUTH_TOKEN from `claude setup-token`, e.g. inside Docker).

Each call is stateless: the system prompt goes to --system-prompt and the conversation is replayed as a transcript.
Claude Code's built-in tools, settings and MCP servers are disabled; our tools use a text protocol:
the model writes <tool_call>{"name": ..., "arguments": {...}}</tool_call> blocks, which are parsed into ToolCalls,
so the agent runtime is identical for every provider.
"""

import asyncio
import json
import os
import re
import shutil
import uuid
from typing import Any

from litellm import CustomLLM, ModelResponse, Usage as LiteUsage
from litellm.llms.custom_llm import CustomLLMError
from litellm.types.utils import ChatCompletionMessageToolCall, Function

from app.config import config


class ClaudeCodeError(Exception):
    pass

_TOOL_CALL = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.S)
_ROLE_TAGS = re.compile(r"</?(assistant|user)>")

TOOL_PROTOCOL = """# Tools
You can call the tools listed below. To call a tool, write a block exactly like this (one block per call; several \
blocks are allowed for independent calls):
<tool_call>{{"name": "<tool name>", "arguments": {{...}}}}</tool_call>
After your tool call block(s), STOP writing. The results are given to you in the next message inside \
<tool_result> tags. Never write <tool_result> yourself and never guess what a tool returns.
When you need no more tools, reply with your final answer and no <tool_call> blocks.

Available tools (arguments are JSON Schema):
{tools}"""


def available() -> bool:
    return shutil.which(config.claude_bin) is not None


def _text(content: Any) -> str:
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict))
    return content or ""


def render_prompt(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None) -> tuple[str, str]:
    """-> (system prompt, user prompt) for one `claude -p` call."""
    system = _text(messages[0]["content"]) if messages and messages[0].get("role") == "system" else ""
    rest = messages[1:] if system else messages
    if tools:
        listing = "\n".join(
            f"- {t['name']}: {t.get('description', '')}\n  arguments: {json.dumps(t.get('parameters', {}))}" for t in tools
        )
        system = f"{system}\n\n{TOOL_PROTOCOL.format(tools=listing)}".strip()

    if len(rest) == 1 and rest[0].get("role") == "user":
        return system, _text(rest[0]["content"])

    names: dict[str, str] = {}
    parts = ["Below is the conversation so far. Write the assistant's next turn only (no role tags)."]
    for m in rest:
        role = m.get("role")
        if role in ("user", "system"):
            parts.append(f"<user>\n{_text(m['content'])}\n</user>")
        elif role == "assistant":
            body = _text(m.get("content"))
            for tc in m.get("tool_calls") or []:
                fn = tc["function"]
                names[tc["id"]] = fn["name"]
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = fn.get("arguments")
                body += f'\n<tool_call>{json.dumps({"name": fn["name"], "arguments": args})}</tool_call>'
            parts.append(f"<assistant>\n{body.strip()}\n</assistant>")
        elif role == "tool":
            cid = m.get("tool_call_id", "")
            parts.append(f'<tool_result call_id="{cid}" name="{names.get(cid, "")}">\n{_text(m["content"])}\n</tool_result>')
    return system, "\n\n".join(parts)


def parse_reply(text: str) -> tuple[str, list[tuple[str, str, dict | None, str | None]]]:
    """-> (visible text, [(call_id, name, arguments, parse_error)])."""
    calls = []
    matches = list(_TOOL_CALL.finditer(text))
    if matches:
        text = text[: matches[-1].end()]  # anything after the last call would be an invented result
    for m in matches:
        raw = m.group(1)
        try:
            obj = json.loads(raw)
            name, args, err = str(obj.get("name", "")), obj.get("arguments") or {}, None
            if not isinstance(args, dict):
                args, err = {}, "arguments must be a JSON object"
        except (json.JSONDecodeError, AttributeError) as e:
            name = (re.search(r'"name"\s*:\s*"([^"]+)"', raw) or [None, "unknown"])[1]
            args, err = {}, str(e)
        calls.append((f"call_{uuid.uuid4().hex[:10]}", name, args, err))
    visible = _ROLE_TAGS.sub("", _TOOL_CALL.sub("", text)).strip()
    return visible, calls


async def run_cli(model: str, system: str, prompt: str, effort: str | None, timeout: float = 900) -> dict[str, Any]:
    cwd = config.data_dir / "claude-cwd"  # empty dir: no CLAUDE.md / project memory gets picked up
    cwd.mkdir(parents=True, exist_ok=True)
    args = [
        config.claude_bin, "-p", "--output-format", "json", "--model", model,
        "--tools", "", "--setting-sources", "", "--strict-mcp-config", "--no-session-persistence",
    ]  # fmt: skip
    if system:
        args += ["--system-prompt", system]
    if effort:
        args += ["--effort", effort]
    # Always use the subscription login, and drop empty values copied from .env.example.
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY" and not (k.startswith("CLAUDE_CODE_") and not v)}
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, cwd=cwd, env=env,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )  # fmt: skip
    except FileNotFoundError as e:
        raise ClaudeCodeError(f"Claude Code CLI not found ({config.claude_bin}). Install it or set AF_CLAUDE_BIN.") from e
    try:
        out, err = await asyncio.wait_for(proc.communicate(prompt.encode()), timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise ClaudeCodeError(f"claude CLI timed out after {timeout}s")

    stdout = out.decode(errors="replace")
    data = None
    for line in reversed(stdout.splitlines()):  # the CLI may print warnings before the JSON result
        if line.startswith("{"):
            try:
                data = json.loads(line)
                break
            except json.JSONDecodeError:
                continue
    if data is None:
        detail = (stdout + err.decode(errors="replace")).strip()[:1500]
        raise ClaudeCodeError(f"claude CLI failed (exit {proc.returncode}): {detail}")
    if data.get("is_error") or data.get("subtype") != "success":
        hint = stdout.splitlines()[0][:300] if stdout and not stdout.startswith("{") else ""
        if "not logged in" in str(data.get("result", "")).lower():
            hint = "Run `claude` once to log in, or set CLAUDE_CODE_OAUTH_TOKEN (from `claude setup-token`) in backend/.env."
        raise ClaudeCodeError(f"claude CLI error: {data.get('result') or data.get('subtype')} {hint}".strip())
    return data


class ClaudeCodeLLM(CustomLLM):
    """LiteLLM handler for `claude-code/*`. Tools arrive in optional_params; effort in extra_body or as `effort`."""

    async def acompletion(self, model, messages, api_base, custom_prompt_dict, model_response: ModelResponse,
                          print_verbose, encoding, api_key, logging_obj, optional_params: dict, *args, **kwargs):  # fmt: skip
        tools = [t["function"] for t in optional_params.get("tools") or [] if t.get("type") == "function"]
        # Direct calls carry effort in extra_body; via the LiteLLM Proxy it arrives as a top-level param.
        effort = optional_params.get("effort") or (optional_params.get("extra_body") or {}).get("effort")
        system, prompt = render_prompt(messages, tools)
        try:
            data = await run_cli(model, system, prompt, effort)
        except ClaudeCodeError as e:
            raise CustomLLMError(status_code=500, message=str(e)) from e

        text, raw_calls = parse_reply(data.get("result") or "")
        msg = model_response.choices[0].message
        msg.content = text
        if raw_calls:
            msg.tool_calls = [
                ChatCompletionMessageToolCall(
                    id=cid, type="function",
                    # Unparseable calls keep their raw text so the runtime can report the JSON error to the model.
                    function=Function(name=name, arguments=json.dumps(args) if err is None else "{"),
                )
                for cid, name, args, err in raw_calls
            ]  # fmt: skip
        model_response.choices[0].finish_reason = "tool_calls" if raw_calls else "stop"
        model_response.model = f"claude-code/{model}"
        u = data.get("usage") or {}
        tokens_in = (u.get("input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0) + (u.get("cache_read_input_tokens") or 0)
        tokens_out = u.get("output_tokens") or 0
        model_response.usage = LiteUsage(prompt_tokens=tokens_in, completion_tokens=tokens_out, total_tokens=tokens_in + tokens_out)
        # LiteLLM has no price for this provider; report the CLI's equivalent API list price. LiteLLM's cost
        # tracking (and the proxy's spend logs) use a provider-supplied response_cost as-is.
        model_response._hidden_params["response_cost"] = float(data.get("total_cost_usd") or 0.0)
        # Which models actually served the call (the CLI may also use a small model for internal steps).
        model_response._hidden_params["served_models"] = list((data.get("modelUsage") or {}).keys())
        return model_response

    def completion(self, *args, **kwargs):
        raise CustomLLMError(status_code=400, message="claude-code models only support async calls (acompletion)")


handler = ClaudeCodeLLM()
