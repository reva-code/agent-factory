#!/bin/sh
# Start the LiteLLM Proxy (http://localhost:4000, Admin UI at /ui) for the Agent Factory.
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
export LITELLM_MASTER_KEY="${LITELLM_MASTER_KEY:-sk-local-agent-factory}"
export DATABASE_URL="postgresql://litellm:litellm@127.0.0.1:5433/litellm"

docker compose -f "$HERE/docker-compose.yml" up -d --wait

# Certificate for the backend's https skill-plugin downloads (LiteLLM's plugin marketplace requires https).
CERTS="$HERE/../certs"
if [ ! -f "$CERTS/localhost.pem" ] && command -v mkcert >/dev/null; then
  mkdir -p "$CERTS"
  (cd "$CERTS" && TRUST_STORES=system mkcert -cert-file localhost.pem -key-file localhost-key.pem localhost 127.0.0.1 ::1)
  echo "Created $CERTS/localhost.pem. Restart the backend to serve skill plugins over https."
fi
cd "$HERE/../backend"
# PYTHONPATH lets the config script and the proxy import the backend's `app` package
# (the proxy loads the claude-code handler, app.llm.claude_code, from it).
export PYTHONPATH="$PWD"
# The proxy's database client is generated from LiteLLM's schema (LiteLLM's Docker image does this at build time).
if ! uv run python -c "from prisma import Prisma" 2>/dev/null; then
  uv run prisma generate --schema "$(uv run python -c 'import litellm,os;print(os.path.join(os.path.dirname(litellm.__file__),"proxy","schema.prisma"))')"
fi
uv run python scripts/litellm_proxy_config.py
exec uv run litellm --config "$HERE/config.yaml" --host 127.0.0.1 --port 4000
