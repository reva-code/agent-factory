"""Built-in tool implementations and the starter skill catalogue.

A skill's `tool_impl` names an entry in TOOL_IMPLS. Skills created through the API/UI can reuse any of these
implementations with their own instructions, or be instruction-only (no tool).
"""

import asyncio
import csv
import html
import io
import os
import re
import resource
import signal
import statistics
import sys
import urllib.parse
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from app.config import config


@dataclass
class ToolContext:
    task_id: str
    agent_id: str
    workspace: Path  # per-task directory; agents can read/write here


ToolFn = Callable[[dict[str, Any], ToolContext], Awaitable[str]]

MAX_TOOL_OUTPUT = 12_000


def _truncate(s: str, n: int = MAX_TOOL_OUTPUT) -> str:
    return s if len(s) <= n else s[:n] + f"\n...[truncated {len(s) - n} chars]"


# ---------- path helpers ----------


def _resolve_readable(path: str, ctx: ToolContext) -> Path:
    p = Path(path)
    if p.is_absolute():
        raise ValueError("absolute paths are not allowed; use a path relative to the task workspace")
    for root in (ctx.workspace, config.shared_dir):
        cand = (root / p).resolve()
        if cand.is_relative_to(root.resolve()) and cand.is_file():
            return cand
    raise FileNotFoundError(f"{path} not found in the task workspace or shared files")


def _resolve_writable(path: str, ctx: ToolContext) -> Path:
    p = Path(path)
    cand = (ctx.workspace / p).resolve()
    if p.is_absolute() or not cand.is_relative_to(ctx.workspace.resolve()):
        raise ValueError("can only write inside the task workspace (use a relative path)")
    return cand


# ---------- tools ----------


async def web_search(args: dict[str, Any], ctx: ToolContext) -> str:
    query = str(args.get("query", "")).strip()
    n = max(1, min(int(args.get("max_results", 5)), 10))
    if not query:
        return "Error: empty query"
    if config.web_search == "duckduckgo":
        try:
            results = await _ddg(query, n)
            if results:
                return "\n\n".join(f"[{i + 1}] {t}\n{u}\n{s}" for i, (t, u, s) in enumerate(results))
        except Exception:
            pass
    return (
        f"[stub web_search] Live search is unavailable, so no external results for: {query!r}.\n"
        "Answer from your own knowledge, say clearly that sources were not verified, and flag anything time-sensitive."
    )


async def _ddg(query: str, n: int) -> list[tuple[str, str, str]]:
    async with httpx.AsyncClient(timeout=10, headers={"User-Agent": "Mozilla/5.0 AgentFactory/0.1"}) as c:
        r = await c.post("https://html.duckduckgo.com/html/", data={"q": query})
        r.raise_for_status()
    titles = re.findall(r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', r.text, re.S)
    snippets = re.findall(r'class="result__snippet"[^>]*>(.*?)</a>', r.text, re.S)
    out = []
    for i, (href, title) in enumerate(titles[:n]):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(html.unescape(href)).query)
        url = q.get("uddg", [href])[0]
        strip = lambda s: html.unescape(re.sub(r"<.*?>", "", s)).strip()  # noqa: E731
        out.append((strip(title), url, strip(snippets[i]) if i < len(snippets) else ""))
    return out


async def run_python(args: dict[str, Any], ctx: ToolContext) -> str:
    """Run untrusted code in a subprocess with CPU/memory/file limits, a scrubbed env and a timeout.

    This is process-level isolation only (no network or filesystem namespace); see README "Security notes".
    """
    code = str(args.get("code", ""))
    timeout = max(1, min(int(args.get("timeout_s", 20)), 60))
    ctx.workspace.mkdir(parents=True, exist_ok=True)
    script = ctx.workspace / f".run_{uuid.uuid4().hex[:8]}.py"
    script.write_text(code)

    def limits():
        resource.setrlimit(resource.RLIMIT_CPU, (timeout, timeout + 1))
        resource.setrlimit(resource.RLIMIT_FSIZE, (50 << 20, 50 << 20))
        for lim in (resource.RLIMIT_AS, resource.RLIMIT_DATA):
            try:
                resource.setrlimit(lim, (1 << 30, 1 << 30))
            except (ValueError, OSError):
                pass  # not enforceable on macOS

    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-I", "-B", script.name,
        cwd=ctx.workspace,
        env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(ctx.workspace), "PYTHONIOENCODING": "utf-8", "MPLBACKEND": "Agg"},
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        preexec_fn=limits,
        start_new_session=True,
    )  # fmt: skip
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout + 5)
    except TimeoutError:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await proc.wait()
        return f"Error: execution timed out after {timeout}s"
    finally:
        script.unlink(missing_ok=True)
    res = f"exit_code: {proc.returncode}\n"
    if out:
        res += f"stdout:\n{out.decode(errors='replace')}\n"
    if err:
        res += f"stderr:\n{err.decode(errors='replace')}\n"
    return _truncate(res)


async def read_file(args: dict[str, Any], ctx: ToolContext) -> str:
    p = _resolve_readable(str(args.get("path", "")), ctx)
    return _truncate(p.read_text(errors="replace"), 50_000)


async def write_file(args: dict[str, Any], ctx: ToolContext) -> str:
    content = str(args.get("content", ""))
    if len(content) > 1_000_000:
        return "Error: content larger than 1 MB"
    p = _resolve_writable(str(args.get("path", "")), ctx)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)
    return f"Wrote {len(content)} chars to {p.relative_to(ctx.workspace.resolve())}"


async def list_files(args: dict[str, Any], ctx: ToolContext) -> str:
    lines = []
    for label, root in (("workspace", ctx.workspace), ("shared", config.shared_dir)):
        if root.exists():
            for f in sorted(root.rglob("*")):
                if f.is_file() and not f.name.startswith("."):
                    lines.append(f"{label}: {f.relative_to(root)} ({f.stat().st_size} bytes)")
    return "\n".join(lines) or "(no files)"


async def analyze_csv(args: dict[str, Any], ctx: ToolContext) -> str:
    if args.get("csv_text"):
        text = str(args["csv_text"])
    else:
        text = _resolve_readable(str(args.get("path", "")), ctx).read_text(errors="replace")
    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows:
        return "No rows found."
    cols = list(rows[0].keys())
    out = [f"rows: {len(rows)}", f"columns: {', '.join(cols)}"]
    for c in cols:
        vals = [r[c] for r in rows if r.get(c) not in (None, "")]
        nums = []
        for v in vals:
            try:
                nums.append(float(v))
            except ValueError:
                break
        else:
            if nums:
                sd = statistics.pstdev(nums) if len(nums) > 1 else 0.0
                out.append(
                    f"- {c} (numeric): n={len(nums)} min={min(nums):g} max={max(nums):g} "
                    f"mean={statistics.fmean(nums):.4g} median={statistics.median(nums):g} std={sd:.4g} sum={sum(nums):g}"
                )
                continue
        top = sorted({v: vals.count(v) for v in set(vals)}.items(), key=lambda kv: -kv[1])[:5]
        out.append(f"- {c} (text): n={len(vals)} unique={len(set(vals))} top={top}")
    out.append("first rows: " + "; ".join(str(r) for r in rows[:3]))
    return _truncate("\n".join(out))


TOOL_IMPLS: dict[str, ToolFn] = {
    "web_search": web_search,
    "run_python": run_python,
    "read_file": read_file,
    "write_file": write_file,
    "list_files": list_files,
    "analyze_csv": analyze_csv,
}


def _schema(props: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


STARTER_SKILLS: list[dict[str, Any]] = [
    {
        "id": "web_search",
        "name": "Web Search",
        "description": "Search the web for current information and sources.",
        "tags": ["research", "search", "web", "information"],
        "instructions": "Use web_search to find facts and sources. Run several focused queries rather than one broad "
        "one. Cite the URLs you relied on. If results are marked [stub], say sources were not verified.",
        "tool": {
            "name": "web_search",
            "description": "Search the web. Returns titles, URLs and snippets.",
            "parameters": _schema(
                {"query": {"type": "string"}, "max_results": {"type": "integer", "minimum": 1, "maximum": 10}},
                ["query"],
            ),
        },
        "tool_impl": "web_search",
    },
    {
        "id": "summarize",
        "name": "Summarize",
        "description": "Condense long text into clear, faithful summaries at the requested length.",
        "tags": ["writing", "summarization", "condense", "tl;dr"],
        "instructions": "When summarizing: preserve the key claims, numbers and caveats; do not add facts that are "
        "not in the source; lead with the main point; match the requested length and audience.",
        "output_schema": {"type": "string"},
    },
    {
        "id": "write_code",
        "name": "Write Code",
        "description": "Write, refactor and explain production-quality code.",
        "tags": ["coding", "software", "programming", "development"],
        "instructions": "Write complete, runnable code with clear names and brief comments where the logic is not "
        "obvious. State assumptions. Prefer the standard library. If you can run or test the code with another tool, do.",
    },
    {
        "id": "run_python",
        "name": "Run Python",
        "description": "Execute Python code in a sandboxed subprocess and return stdout/stderr.",
        "tags": ["coding", "python", "execution", "compute", "data"],
        "instructions": "Use run_python to verify code, compute exact numbers, or transform data. Print the results "
        "you need. Files you create land in the task workspace. There is a timeout (max 60s) and no network access "
        "should be assumed. pandas is available.",
        "tool": {
            "name": "run_python",
            "description": "Run a Python 3 script and return exit code, stdout and stderr.",
            "parameters": _schema(
                {"code": {"type": "string"}, "timeout_s": {"type": "integer", "minimum": 1, "maximum": 60}},
                ["code"],
            ),
        },
        "tool_impl": "run_python",
    },
    {
        "id": "read_file",
        "name": "Read File",
        "description": "Read files from the task workspace or the shared input folder.",
        "tags": ["files", "io", "documents", "input"],
        "instructions": "Use read_file to load documents or data by relative path. Files written by other agents in "
        "this task are in the same workspace.",
        "tool": {
            "name": "read_file",
            "description": "Read a text file by path relative to the task workspace or shared folder.",
            "parameters": _schema({"path": {"type": "string"}}, ["path"]),
        },
        "tool_impl": "read_file",
    },
    {
        "id": "write_file",
        "name": "Write File",
        "description": "Save deliverables (reports, code, data) to the task workspace.",
        "tags": ["files", "io", "output", "deliverable"],
        "instructions": "Use write_file to save substantial deliverables (e.g. report.md, script.py) so other agents "
        "and the user can access them. Mention the filename in your answer.",
        "tool": {
            "name": "write_file",
            "description": "Write a text file inside the task workspace (relative path).",
            "parameters": _schema({"path": {"type": "string"}, "content": {"type": "string"}}, ["path", "content"]),
        },
        "tool_impl": "write_file",
    },
    {
        "id": "data_analysis",
        "name": "Data Analysis",
        "description": "Profile CSV datasets and compute descriptive statistics.",
        "tags": ["data", "analysis", "statistics", "csv", "analytics"],
        "instructions": "Start with analyze_csv to profile a dataset (columns, types, summary stats). For deeper "
        "analysis use run_python if available. Report numbers precisely and explain what they mean.",
        "tool": {
            "name": "analyze_csv",
            "description": "Profile a CSV (by path or inline text): row count, columns, numeric stats, top values.",
            "parameters": _schema({"path": {"type": "string"}, "csv_text": {"type": "string"}}, []),
        },
        "tool_impl": "analyze_csv",
    },
    {
        "id": "critique",
        "name": "Critique & Review",
        "description": "Review work for correctness, clarity and completeness, and suggest concrete fixes.",
        "tags": ["review", "critique", "quality", "feedback", "editing"],
        "instructions": "When reviewing: check factual accuracy, logic, completeness against the requirement, and "
        "clarity. List concrete issues ordered by severity, each with a suggested fix. End with a verdict: "
        "APPROVE or REVISE.",
    },
]
