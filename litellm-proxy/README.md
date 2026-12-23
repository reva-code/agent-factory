# LiteLLM Proxy

When enabled, the Agent Factory sends **every model call through the LiteLLM Proxy** and keeps the proxy in sync:

* **Skills** in two places:
  * the **Skills page** of the Admin UI (LiteLLM's Claude Code plugin marketplace / Skill Hub), one plugin per skill
    (`af-<skill>`), installable with Claude Code
  * the proxy's Skills API store (`/v1/skills`), in the Agent Skills format (a zip with `SKILL.md`)
* **Agents** in the proxy's agent registry as **A2A agent cards**.
* **One virtual key per agent**, so each agent shows as *Active* and its model calls are attributed to it.

The proxy's Admin UI then shows skills, agents, models, every request (tagged `purpose:…`, `agent:…`, `task:…`) and
spend per agent.

## Start it

```bash
litellm-proxy/start.sh        # Postgres in Docker + the proxy natively on http://127.0.0.1:4000
```

The proxy runs natively, not in Docker, so `claude-code/*` models can use the Claude Code CLI and your Claude login.
It uses the backend's Python environment and imports the same `claude-code` handler (`app.llm.claude_code`).
`start.sh` also generates `config.yaml` (the model list, from Settings → Available models) and, the first time, the
proxy's Prisma database client.

### Skill plugins need local HTTPS (one-time)

LiteLLM's plugin marketplace only accepts `https://` downloads, so the backend serves plugin zips on
`https://localhost:8443/plugins/<skill>.zip` with a certificate from [mkcert](https://github.com/FiloSottile/mkcert):

```bash
brew install mkcert
mkcert -install        # trust mkcert's local CA on this Mac (asks for your password); needed to install plugins
```

`start.sh` creates `certs/localhost.pem` if it's missing; restart the backend afterwards. Without a certificate the
backend skips the plugin marketplace (everything else still syncs).

Then point the backend at it in `backend/.env` (already set up on this machine) and restart the backend:

```
AF_LITELLM_PROXY_URL=http://127.0.0.1:4000
AF_LITELLM_PROXY_KEY=sk-local-agent-factory
```

Dashboard: http://localhost:4000/ui → username `admin`, password `sk-local-agent-factory` (set `LITELLM_MASTER_KEY`
before starting, and `AF_LITELLM_PROXY_KEY` to match, to change it).

## How it works

* **Model calls.** The gateway calls `litellm.acompletion("litellm_proxy/<model>", api_base=<proxy>)`. The proxy looks
  `<model>` up in its model list (same names as in the app: `claude-code/opus`, `anthropic/claude-opus-5-5`, …).
  Agents call with their own key; the Super Agent and guards use the main key. Requests are tagged `purpose:<…>` (and
  `agent:<id>`, `task:<id>` for agent calls). The cost comes back in the proxy's `x-litellm-response-cost` header; for
  `claude-code/*` it is the CLI's equivalent API price.
* **Sync** (`backend/app/services/proxy_sync.py`). Creating, editing or deleting a skill or an agent (including agents
  the Super Agent creates) updates the proxy in the background. The backend also reconciles everything on startup, and
  `POST /api/proxy/sync` forces it. If the proxy is down, changes here still succeed, and the error shows in Settings
  until the next sync.
  * Each skill is a Claude Code plugin `af-<skill>` (version `<skill version>.0.0`, category "Agent Factory") whose
    source is the backend's https download, with its sha256. The archive holds `.claude-plugin/plugin.json` and
    `skills/<skill>/SKILL.md` (instructions, tool definition, tags). New versions update the plugin.
  * Skills are also stored with `custom_llm_provider=litellm_proxy`. The proxy can't update a skill, so a new version
    replaces the old entry. Unchanged skills are not re-uploaded.
  * Proxy agents are matched by `agent_name` == agent id. Only names starting with `agt_` are managed, so agents added
    by hand are left alone.
  * Each agent's key (alias `agent-factory/<agent id>`) is stored in the backend's `proxy_links` table and checked on
    every sync; a key the proxy lost (for example after its database was reset) is re-issued. If an agent's key is
    rejected mid-task, the call falls back to the main key.
* **Card contents and calling agents.** Each card has the name, role (description), version and skills, and its `url`
  is the agent's A2A endpoint on the backend (`AF_PUBLIC_URL/a2a/<agent id>`). The proxy advertises its own address
  instead and forwards A2A calls to it, so any A2A client with a proxy key can call an agent:

  ```bash
  K="Authorization: Bearer sk-local-agent-factory"
  ID=$(curl -s localhost:4000/v1/agents -H "$K" | python3 -c "import json,sys;print([a['agent_id'] for a in json.load(sys.stdin) if a['agent_name']=='agt_writer'][0])")
  curl -s localhost:4000/a2a/$ID -H "$K" -H 'content-type: application/json' -d '{"jsonrpc":"2.0","id":"1","method":"message/send",
    "params":{"message":{"kind":"message","messageId":"m1","role":"user","parts":[{"kind":"text","text":"Write a two-line poem about the sea."}]}}}'
  ```

  The proxy needs `a2a-sdk` for this (installed with the backend).

  Once an agent is published, the backend's own card (`AF_PUBLIC_URL/a2a/<agent id>/.well-known/agent-card.json`)
  also points at the proxy (`<hub>/a2a/<proxy agent id>`), so callers who find it there go through the proxy too.
  `<hub>` is `AF_A2A_HUB_URL` (the address other people use, e.g. `https://aihub.example.com`), defaulting to
  `AF_LITELLM_PROXY_URL`. Set `AF_LITELLM_PROXY_MODELS=false` to keep publishing to the proxy while calling models
  directly. When `AF_AGENT_REPO` is set (agents published to GitHub), the cards point at the GitHub folders instead
  and the proxy is a catalog: calls through it don't reach the agents (see the main README).

## Turning it off

Remove the two `AF_LITELLM_PROXY_*` lines from `backend/.env` and restart the backend: calls go through LiteLLM
directly again. Stop the proxy with Ctrl-C and the database with `docker compose -f litellm-proxy/docker-compose.yml down`
(add `-v` to delete its data).

The main `docker compose` stack always calls models directly: the proxy listens on the host's 127.0.0.1 only.
