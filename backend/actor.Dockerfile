# Agent Factory agent runtime for AX mode: the AX demo's Claude task-runner image (Debian, Python 3.12, Claude Code,
# git) plus the Agent Factory's agent code. Its /usr/local/bin/ax-task-runner is the actor server (app/actor/server.py),
# which serves the AX runner contract (/healthz, /readyz on port 80) and the job API.
#
#   scripts/build_actor_image.sh      builds, pushes to the kind registry and prints the digest to use
FROM localhost:5001/ax-task-runner-claude@sha256:38645b30a5b49a88c6c521c6858c2f607c8089502184e584b2dc9965a899415c

USER root
RUN pip install --no-cache-dir \
      litellm==1.105.1 fastapi==0.143.1 "uvicorn[standard]==0.54.0" "sqlalchemy[asyncio]==2.1.4" aiosqlite==0.22.1 \
      greenlet==3.5.6 pydantic==2.14.1 pydantic-settings==2.16.0 httpx==0.28.1 python-dotenv==1.2.4 \
      pandas==3.0.6 numpy==2.5.4

COPY app /opt/agent-factory/app
COPY actor-entry.sh /usr/local/bin/ax-task-runner
RUN chmod 755 /usr/local/bin/ax-task-runner && mkdir -p /workspace && chown claudeuser /workspace

ENV PYTHONPATH=/opt/agent-factory PYTHONUNBUFFERED=1
USER claudeuser
ENTRYPOINT ["/usr/local/bin/ax-task-runner"]
