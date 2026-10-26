"""Tokens for AX sandboxes, read from the secrets directory (default ~/.ax-demo-secrets).

Token values only ever go into a Task manifest written to a 0600 file that is deleted right after `ax apply`.
They are never logged, stored, emitted as events or returned by the API. Errors name the file, not the value.
"""

import re
from pathlib import Path

MASKS = [
    (re.compile(r"(ghp_|gho_|ghs_|github_pat_)[A-Za-z0-9_]+"), r"\1***"),
    (re.compile(r"sk-ant-[A-Za-z0-9_-]+"), "sk-ant-***"),
    (re.compile(r"//[^/@\s]+@"), "//***@"),
]


def mask(text: str) -> str:
    for pattern, repl in MASKS:
        text = pattern.sub(repl, text)
    return text


class SecretError(Exception):
    pass


def _read(secrets_dir: str, name: str) -> str:
    path = Path(secrets_dir).expanduser() / name
    if not path.is_file():
        raise SecretError(f"{path} is missing")
    value = "".join(path.read_text().split())  # tokens never contain whitespace; drop pasted line breaks
    if not value:
        raise SecretError(f"{path} is empty")
    return value


def token_kind(value: str) -> str:
    if value.startswith("sk-ant-oat"):
        return "subscription"
    if value.startswith("sk-ant-api"):
        return "api_key"
    return "unknown"


def claude_env(secrets_dir: str) -> tuple[str, str]:
    """(env var name, token) for Claude Code. Only the subscription token from `claude setup-token` is accepted."""
    value = _read(secrets_dir, "claude-token")
    kind = token_kind(value)
    if kind != "subscription":
        what = "an Anthropic API key" if kind == "api_key" else "an unrecognized token"
        raise SecretError(
            f"{Path(secrets_dir).expanduser() / 'claude-token'} holds {what}. Run `claude setup-token` and put the "
            "subscription token it prints (sk-ant-oat…) in that file."
        )
    return "CLAUDE_CODE_OAUTH_TOKEN", value


def github_token(secrets_dir: str) -> str:
    return _read(secrets_dir, "github-token")


def status(secrets_dir: str) -> dict[str, str]:
    """Safe-to-show summary: which files exist and what kind of token each holds."""
    out = {}
    for name in ("claude-token", "github-token"):
        try:
            value = _read(secrets_dir, name)
        except SecretError as e:
            out[name] = "missing" if "missing" in str(e) else "empty"
            continue
        if name == "claude-token":
            out[name] = {"subscription": "subscription token", "api_key": "API key (not used)"}.get(token_kind(value), "unrecognized")
        else:
            out[name] = "present"
    return out
