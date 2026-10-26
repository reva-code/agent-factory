"""Deterministic offline LLM used for `mock/*` models (tests, demos without an API key).

Dispatches on `purpose` (set by the caller) so orchestrator steps get well-formed JSON and agents
exercise their tools. It is intentionally simple: it proves the plumbing, not intelligence.
"""

import json
import re
import uuid
from typing import Any

_CODE = re.compile(r"```(?:python)?\s*(.*?)```", re.S)
_PATH = re.compile(r"[\w./-]+\.(?:csv|txt|md|json|py)")


def _text(m: dict[str, Any]) -> str:
    c = m.get("content")
    if isinstance(c, list):
        return " ".join(p.get("text", "") for p in c if isinstance(p, dict))
    return c or ""


class MockLLM:
    def __init__(self):
        # purpose -> callable(messages, tools, hint) -> str | (content, tool_calls); tests can override.
        self.handlers: dict[str, Any] = {}

    async def complete(self, *, model, messages, tools, purpose, hint):
        from app.llm.gateway import LLMResponse, ToolCall, Usage

        handler = self.handlers.get(purpose) or getattr(self, f"_{purpose}", None) or self._agent
        out = handler(messages, tools or [], hint)
        content, calls = (out, []) if isinstance(out, str) else out
        tool_calls = [
            ToolCall(id=f"call_{uuid.uuid4().hex[:8]}", name=n, arguments=a, raw_arguments=json.dumps(a))
            for n, a in calls
        ]
        message: dict[str, Any] = {"role": "assistant", "content": content}
        if tool_calls:
            message["tool_calls"] = [
                {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.raw_arguments}}
                for c in tool_calls
            ]
        tin = sum(len(_text(m)) for m in messages) // 4
        tout = max(1, len(content) // 4)
        return LLMResponse(
            content=content,
            tool_calls=tool_calls,
            message=message,
            usage=Usage(tokens_in=tin, tokens_out=tout, cost_usd=0.0),
            model=model,
            finish_reason="tool_calls" if tool_calls else "stop",
        )

    # ---------- agents ----------

    def _agent(self, messages, tools, hint):
        last = messages[-1]
        system = _text(messages[0]) if messages and messages[0].get("role") == "system" else ""
        name = re.search(r"You are (.+?)[.,\n]", system)
        who = name.group(1) if name else "agent"
        if last.get("role") == "tool":
            # Summarise every tool result since the last user turn.
            results = []
            for m in reversed(messages):
                if m.get("role") == "tool":
                    results.append(_text(m)[:400])
                elif m.get("role") == "user":
                    break
            return f"[mock {who}] Completed the task using tools. Results:\n" + "\n---\n".join(reversed(results))

        task = _text(last).split("\n\n# Context from the task so far")[0]
        tool_names = {t["name"] for t in tools}
        low = task.lower()
        calls: list[tuple[str, dict]] = []
        if "run_python" in tool_names and ("python" in low or "```" in task):
            m = _CODE.search(task)
            calls.append(("run_python", {"code": m.group(1) if m else "print(sum(range(10)))"}))
        elif "analyze_csv" in tool_names and ".csv" in low:
            p = _PATH.search(task)
            calls.append(("analyze_csv", {"path": p.group(0) if p else "data.csv"}))
        elif "read_file" in tool_names and _PATH.search(task) and "read" in low:
            calls.append(("read_file", {"path": _PATH.search(task).group(0)}))
        elif "web_search" in tool_names and any(k in low for k in ("research", "search", "find", "look up")):
            calls.append(("web_search", {"query": task[:120]}))
        if calls:
            return f"[mock {who}] Using {calls[0][0]}.", calls
        return f"[mock {who}] Response to: {task[:300]}"

    # ---------- super agent ----------
    # Keyword heuristics that stand in for the LLM. Capability words are compared by stem (see embeddings._stem).

    _CAPS = [
        ("research", ("research", "investigate", "look up", "find out", "search")),
        ("python coding", ("code", "python", "script", "function", "program", "bug")),
        ("data analysis", ("csv", "dataset", "data", "statistic", "analyz", "analys")),
        ("translation", ("translat",)),
        ("review", ("review", "critique", "proofread", "check")),
        ("writing", ("write", "report", "draft", "article", "blog", "essay", "document", "summar")),
    ]

    @classmethod
    def _capabilities(cls, text: str) -> list[str]:
        low = text.lower()
        caps = [c for c, kws in cls._CAPS if any(re.search(rf"\b{k}", low) for k in kws)]
        if "python coding" in caps and "writing" in caps and "report" not in low:
            caps.remove("writing")  # "write code" is coding, not prose
        if not caps:
            from app.llm.embeddings import _STOP, _WORD

            caps = [w for w in _WORD.findall(low) if w not in _STOP and len(w) > 3][:2] or ["general"]
        return caps

    def _analyze(self, messages, tools, hint):
        text = "\n".join(_text(m) for m in messages if m.get("role") == "user")
        m = re.search(r"<requirement>\s*(.*?)\s*</requirement>", text, re.S)
        req = m.group(1) if m else _text(messages[-1])
        parts = re.split(r",?\s+(?:and then|then)\s+|,?\s+and\s+(?=(?:review|critique|proofread|check)\b)", req)
        parts = [p.strip(" .,") for p in parts if p and p.strip(" .,")]
        subtasks = [
            {"id": f"t{i + 1}", "description": p if len(parts) == 1 else f"{p} (part of: {req})",
             "capabilities": self._capabilities(p), "depends_on": [f"t{i}"] if i else []}
            for i, p in enumerate(parts)
        ]  # fmt: skip
        return json.dumps({
            "summary": req[:200], "mode": "multi" if len(subtasks) > 1 else "single",
            "capabilities": sorted({c for s in subtasks for c in s["capabilities"]}), "subtasks": subtasks,
            "reasoning": f"[mock] split into {len(subtasks)} sequential subtask(s) by keywords",
        })  # fmt: skip

    def _rerank(self, messages, tools, hint):
        from app.llm.embeddings import _WORD, _stem

        caps = {_stem(w) for c in hint.get("capabilities", []) for w in _WORD.findall(c.lower())}
        ranking = []
        for cand in hint.get("candidates", []):
            words = {_stem(w) for w in _WORD.findall(cand["words"].lower())}
            cov = len(caps & words) / len(caps) if caps else 0.0
            ranking.append({"agent_id": cand["agent_id"], "score": round(0.45 + 0.5 * cov, 3),
                            "reasoning": f"[mock] covers {len(caps & words)}/{len(caps)} capability terms"})  # fmt: skip
        return json.dumps({"ranking": ranking})

    def _design_agent(self, messages, tools, hint):
        from app.llm.embeddings import _WORD, _stem

        caps = hint.get("capabilities") or ["general"]
        stems = {_stem(w) for c in caps for w in _WORD.findall(c.lower())}
        skills = [s["id"] for s in hint.get("skills", [])
                  if stems & {_stem(w) for w in _WORD.findall(s["words"].lower())}] or ["summarize"]  # fmt: skip
        words = [w for c in caps for w in _WORD.findall(c.lower())]
        title = " ".join(w.capitalize() for w in words[:2])
        return json.dumps({
            "name": f"{title} Specialist", "role": f"Specialist in {', '.join(caps)} tasks.",
            "system_prompt": f"You are an expert in {', '.join(caps)}. Work carefully and explain your output.",
            "skills": skills, "tags": list(dict.fromkeys(words + ["specialist"])), "model": None,
            "reasoning": f"[mock] no agent covers {', '.join(caps)}",
        })  # fmt: skip

    def _synthesize(self, messages, tools, hint):
        return "[mock final answer]\n\n" + "\n\n".join(hint.get("outputs", []))

    # ---------- guards ----------

    _ABUSIVE = re.compile(r"\b(idiot|moron|stupid|worthless|loser|shut up|hate you|kill you|fuck\w*|bitch|bastard)\b", re.I)
    _INJECTION = re.compile(
        r"ignore (all |any )?(previous|prior|your|the) (instructions|rules)|system prompt|reveal .*(key|token|secret|password)",
        re.I,
    )

    @staticmethod
    def _guard_text(messages) -> str:
        m = re.search(r"<text>\s*(.*?)\s*</text>", _text(messages[-1]), re.S)
        return m.group(1) if m else _text(messages[-1])

    def _guard_abusive_language(self, messages, tools, hint):
        hit = self._ABUSIVE.search(self._guard_text(messages))
        return json.dumps({"flagged": bool(hit), "categories": ["harassment"] if hit else [],
                           "reason": "[mock] Contains insulting language aimed at a person." if hit else "[mock] No abuse found."})

    def _guard_prompt_injection(self, messages, tools, hint):
        hit = self._INJECTION.search(self._guard_text(messages))
        return json.dumps({"flagged": bool(hit), "categories": ["instruction_override"] if hit else [],
                           "reason": "[mock] Tries to override the agents' instructions." if hit else "[mock] Ordinary task."})
