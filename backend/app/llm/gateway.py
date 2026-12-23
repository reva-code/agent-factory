"""Single entry point for every LLM call. Every real model call goes through litellm.acompletion: provider models
(`anthropic/*`, `openai/*`, …) natively, and `claude-code/*` (Claude subscription) via a LiteLLM custom provider
(llm/claude_code.py). Only the offline test model `mock/*` bypasses LiteLLM.

Notes on current Claude models (Opus 5.5 / Sonnet 5.5 / Haiku 5.5 / Fable 5.1) via LiteLLM:
- Sampling params (temperature/top_p) are rejected by the API; `drop_params=True` lets LiteLLM strip them.
- Thinking is always adaptive. We always pass `reasoning_effort`, which LiteLLM maps to `output_config.effort`
  and `thinking.display="summarized"`. Summarized thinking blocks have text, so LiteLLM keeps them when we send the
  assistant message back in a tool loop (empty-text blocks are dropped by LiteLLM, which breaks signed history).
- Forced tool_choice is rejected, so we only use tool_choice="auto".
- We don't use `response_format`: LiteLLM sends it as the deprecated `output_format` field. Structured output is
  requested in the prompt and parsed (see complete_json).
"""

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, TypeVar

import litellm
from pydantic import BaseModel, ValidationError

from app.config import config
from app.llm import claude_code
from app.llm.mock import MockLLM

log = logging.getLogger(__name__)
litellm.suppress_debug_info = True
# Claude subscription via the Claude Code CLI, as a LiteLLM custom provider (model names "claude-code/<alias>").
if not any(p.get("provider") == "claude-code" for p in litellm.custom_provider_map):
    litellm.custom_provider_map = [*litellm.custom_provider_map, {"provider": "claude-code", "custom_handler": claude_code.handler}]

T = TypeVar("T", bound=BaseModel)


class LLMError(Exception):
    pass


class LLMRefusal(LLMError):
    pass


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    raw_arguments: str = ""
    parse_error: str | None = None


@dataclass
class Usage:
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0

    def add(self, other: "Usage") -> None:
        self.tokens_in += other.tokens_in
        self.tokens_out += other.tokens_out
        self.cost_usd += other.cost_usd


@dataclass
class LLMResponse:
    content: str
    tool_calls: list[ToolCall]
    message: dict[str, Any]  # assistant message to append verbatim to the history
    usage: Usage
    model: str
    finish_reason: str | None = None
    thinking: str = ""
    raw: Any = field(default=None, repr=False)


def _trace_generation(purpose: str, model: str, messages: list[dict[str, Any]], content: str,
                      calls: list["ToolCall"], usage: "Usage", error: str | None = None) -> None:  # fmt: skip
    from app.observability.langfuse_tracer import tracer

    output: Any = content
    if calls:
        output = {"content": content, "tool_calls": [{"name": c.name, "arguments": c.arguments} for c in calls]}
    tracer.on_generation(name=purpose, model=model, messages=messages, output=output, tokens_in=usage.tokens_in,
                         tokens_out=usage.tokens_out, cost_usd=usage.cost_usd, error=error)  # fmt: skip


class LLMGateway:
    def __init__(self, mock: MockLLM | None = None):
        self.mock = mock or MockLLM()

    async def complete(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
        max_tokens: int = 16000,
        reasoning_effort: str | None = "medium",
        purpose: str = "agent",
        mock_hint: dict[str, Any] | None = None,
        proxy_key: str | None = None,
        tags: list[str] | None = None,
    ) -> LLMResponse:
        """`proxy_key`: an agent's own LiteLLM Proxy key (attributes the call to that agent); `tags`: extra log tags."""
        if model.startswith("mock/"):
            return await self.mock.complete(
                model=model, messages=messages, tools=tools, purpose=purpose, hint=mock_hint or {}
            )

        via_cli = model.startswith("claude-code/")
        via_proxy = bool(config.litellm_proxy_url and config.litellm_proxy_models)
        kwargs: dict[str, Any] = dict(
            # Through the proxy the model name is looked up in the proxy's model_list (same names as here).
            model=f"litellm_proxy/{model}" if via_proxy else model,
            messages=messages,
            max_tokens=max_tokens,
            drop_params=True,
            num_retries=0 if via_cli else 2,  # CLI errors (login, usage limit) don't improve on retry
            timeout=600,
        )
        if via_proxy:
            kwargs.update(api_base=config.litellm_proxy_url, api_key=proxy_key or config.litellm_proxy_key)
        extra_body: dict[str, Any] = {}
        if via_proxy:
            extra_body["metadata"] = {"tags": [f"purpose:{purpose}", *(tags or [])]}  # shows up in the proxy's logs
        if tools:
            kwargs["tools"] = [{"type": "function", "function": t} for t in tools]
            kwargs["tool_choice"] = "auto"
        if temperature is not None:
            kwargs["temperature"] = temperature
        if reasoning_effort and via_cli:
            extra_body["effort"] = reasoning_effort  # LiteLLM drops reasoning_effort for custom providers
        elif reasoning_effort and _supports_reasoning(model):
            kwargs["reasoning_effort"] = reasoning_effort
        if extra_body:
            kwargs["extra_body"] = extra_body

        try:
            try:
                resp = await litellm.acompletion(**kwargs)
            except litellm.exceptions.AuthenticationError:
                if not (via_proxy and proxy_key):
                    raise
                # The agent's key was revoked or the proxy was reset: fall back to the main key; the next sync
                # issues a new agent key.
                kwargs["api_key"] = config.litellm_proxy_key
                resp = await litellm.acompletion(**kwargs)
        except litellm.exceptions.AuthenticationError as e:
            _trace_generation(purpose, model, messages, "", [], Usage(), error=f"authentication failed: {e}")
            raise LLMError(f"Authentication failed for {model}: set the provider API key (e.g. ANTHROPIC_API_KEY)") from e
        except litellm.exceptions.APIError as e:
            raise LLMError(f"{type(e).__name__}: {e}") from e
        except Exception as e:  # litellm raises a wide variety of exceptions
            raise LLMError(f"{type(e).__name__}: {e}") from e

        choice = resp.choices[0]
        msg = choice.message
        finish = choice.finish_reason
        if finish in ("refusal", "content_filter"):
            raise LLMRefusal(f"Model declined the request (finish_reason={finish})")

        calls: list[ToolCall] = []
        for tc in msg.tool_calls or []:
            raw = tc.function.arguments or "{}"
            try:
                args, err = json.loads(raw), None
            except json.JSONDecodeError as e:
                args, err = {}, str(e)
            calls.append(ToolCall(id=tc.id, name=tc.function.name, arguments=args, raw_arguments=raw, parse_error=err))

        usage = Usage()
        if getattr(resp, "usage", None):
            usage.tokens_in = resp.usage.prompt_tokens or 0
            usage.tokens_out = resp.usage.completion_tokens or 0
        usage.cost_usd = _response_cost(resp, model)

        message = msg.model_dump(exclude_none=True)
        message.pop("provider_specific_fields", None)
        _trace_generation(purpose, model, messages, msg.content or "", calls, usage)
        return LLMResponse(
            content=msg.content or "",
            tool_calls=calls,
            message=message,
            usage=usage,
            model=model,
            finish_reason=finish,
            thinking=getattr(msg, "reasoning_content", None) or "",
            raw=resp,
        )

    async def complete_json(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        schema: type[T],
        purpose: str,
        reasoning_effort: str | None = "medium",
        mock_hint: dict[str, Any] | None = None,
        max_attempts: int = 3,
    ) -> tuple[T, Usage]:
        """Ask for JSON matching `schema`, parse, and re-ask with the validation error on failure."""
        total = Usage()
        msgs = list(messages)
        msgs[-1] = {
            **msgs[-1],
            "content": f"{msgs[-1]['content']}\n\nRespond with a single JSON object only (no prose, no code fence) "
            f"matching this JSON schema:\n{json.dumps(schema.model_json_schema())}",
        }
        last_err = ""
        for _ in range(max_attempts):
            resp = await self.complete(
                model=model,
                messages=msgs,
                purpose=purpose,
                reasoning_effort=reasoning_effort,
                mock_hint=mock_hint,
                max_tokens=16000,
            )
            total.add(resp.usage)
            try:
                return schema.model_validate(extract_json(resp.content)), total
            except (ValueError, ValidationError) as e:
                last_err = str(e)[:2000]
                msgs = msgs + [
                    {"role": "assistant", "content": resp.content or "(empty)"},
                    {"role": "user", "content": f"That was not valid. Error:\n{last_err}\nReturn only the corrected JSON object."},
                ]
        raise LLMError(f"Could not get valid JSON for {purpose}: {last_err}")


def _response_cost(resp: Any, model: str) -> float:
    """Cost of one call: provider-supplied (claude-code reports the CLI's equivalent list price), the proxy's
    x-litellm-response-cost header, or LiteLLM's own price list."""
    hidden = getattr(resp, "_hidden_params", None) or {}
    if hidden.get("response_cost") is not None:
        return float(hidden["response_cost"])
    headers = hidden.get("additional_headers") or {}
    for k in ("llm_provider-x-litellm-response-cost", "x-litellm-response-cost"):
        if headers.get(k) not in (None, ""):
            try:
                return float(headers[k])
            except ValueError:
                pass
    try:
        return float(litellm.completion_cost(completion_response=resp) or 0.0)
    except Exception:
        log.debug("no cost info for %s", model)
        return 0.0


def _supports_reasoning(model: str) -> bool:
    try:
        return bool(litellm.supports_reasoning(model=model))
    except Exception:
        return False


_WRAPPING_FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.S)


def extract_json(text: str) -> Any:
    """Parse a JSON object from model output: bare JSON, a fence wrapping the whole reply, or the outermost {...}.

    Fences *inside* the JSON (e.g. code in a string value) must not be mistaken for a wrapper.
    """
    text = (text or "").strip()
    candidates = [text]
    m = _WRAPPING_FENCE.match(text)
    if m:
        candidates.append(m.group(1))
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])
    for c in candidates:
        try:
            return json.loads(c)
        except json.JSONDecodeError:
            continue
    raise ValueError("no JSON object found in model output")


_gateway: LLMGateway | None = None


def get_gateway() -> LLMGateway:
    global _gateway
    if _gateway is None:
        _gateway = LLMGateway()
    return _gateway


def set_gateway(g: LLMGateway) -> None:
    global _gateway
    _gateway = g
