"""Process-level configuration (env vars / .env). Runtime-tunable settings live in the DB (see services/settings.py)."""

from pathlib import Path

from dotenv import load_dotenv
from pydantic_settings import BaseSettings, SettingsConfigDict

# LiteLLM reads provider keys (ANTHROPIC_API_KEY, ...) from os.environ, so load .env into the environment.
load_dotenv()


class Config(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AF_", env_file=".env", extra="ignore")

    database_url: str = "sqlite+aiosqlite:///./data/agent_factory.db"
    data_dir: Path = Path("./data")

    # Defaults for the DB-backed runtime settings (used on first boot only).
    # "auto": anthropic/* if ANTHROPIC_API_KEY is set, else claude-code/* (Claude subscription via the CLI) if the
    # `claude` CLI is installed, else the offline mock.
    default_model: str = "auto"
    orchestrator_model: str = "auto"

    # Claude Code CLI used by claude-code/* models (runs on a Claude subscription login).
    claude_bin: str = "claude"

    # Optional LiteLLM Proxy (see litellm-proxy/). When set, every model call is sent through it and agents are
    # published to it as A2A agent cards.
    litellm_proxy_url: str | None = None
    litellm_proxy_key: str = "sk-local-agent-factory"
    # False: keep publishing skills and agents to the proxy, but call models directly.
    litellm_proxy_models: bool = True
    # Address other people use to reach the proxy (the AI hub); agent cards point there. Default: litellm_proxy_url.
    a2a_hub_url: str | None = None
    # GitHub repository ("owner/name") that every agent is published to as a Claude Code plugin, so anyone with
    # access can use it without the Agent Factory (see app/services/github_sync.py). Pushed with `gh` login.
    agent_repo: str | None = None
    agent_repo_branch: str = "main"
    # Base URL of this API, used in published agent cards.
    public_url: str = "http://localhost:8000"

    # HTTPS server for skill plugin downloads (LiteLLM's Claude Code plugin marketplace requires https sources).
    # Starts when the certificate files exist (create them with mkcert; see litellm-proxy/README.md).
    plugin_server: bool = True
    plugin_https_port: int = 8443
    tls_cert_file: str = str(Path(__file__).resolve().parents[2] / "certs" / "localhost.pem")
    tls_key_file: str = str(Path(__file__).resolve().parents[2] / "certs" / "localhost-key.pem")

    # "fastembed" (local ONNX model, no API key) or "hash" (deterministic bag-of-words; used in tests).
    embeddings: str = "fastembed"
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_cache_dir: Path | None = None  # default: <data_dir>/models

    # "duckduckgo" (real search, falls back to stub on failure) or "stub".
    web_search: str = "duckduckgo"

    # OWL reasoner for the ontology (app/ontology): "hermit" or "pellet", run with this Java (Pellet needs Java 25+).
    ontology_reasoner: str = "hermit"
    java_bin: str = "/opt/homebrew/opt/openjdk/bin/java" if Path("/opt/homebrew/opt/openjdk/bin/java").exists() else "java"

    seed: bool = True
    cors_origins: list[str] = ["http://localhost:5173", "http://localhost:8080", "http://localhost:3000"]

    @property
    def plugin_base_url(self) -> str:
        return f"https://localhost:{self.plugin_https_port}"

    @property
    def workspace_dir(self) -> Path:
        return self.data_dir / "workspaces"

    @property
    def shared_dir(self) -> Path:
        """Read-only files every agent can read (put input documents/CSVs here)."""
        return self.data_dir / "shared"


def resolve_auto_model() -> str:
    import os
    import shutil

    if os.environ.get("ANTHROPIC_API_KEY"):
        return "anthropic/claude-opus-5-5"
    if shutil.which(config.claude_bin):
        return "claude-code/opus"
    return "mock/echo"


config = Config()
