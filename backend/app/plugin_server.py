"""HTTPS server for skill plugin downloads (https://localhost:8443/plugins/<skill id>.zip).

LiteLLM's Claude Code plugin marketplace only accepts https sources, so this runs next to the main API (inside the
same process) with a locally trusted certificate (mkcert; see litellm-proxy/README.md).
"""

import asyncio
import contextlib
import logging
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Response

from app import db
from app.config import config
from app.services import skills as skill_svc
from app.services.errors import NotFound
from app.services.skill_packages import plugin_archive

log = logging.getLogger(__name__)

plugin_app = FastAPI(title="Agent Factory skill plugins", docs_url=None, redoc_url=None, openapi_url=None)


@plugin_app.get("/plugins/{skill_id}.zip")
async def plugin_zip(skill_id: str):
    async with db.SessionLocal() as s:
        try:
            skill = await skill_svc.get_skill(s, skill_id)
        except NotFound:
            raise HTTPException(404, "skill not found") from None
    return Response(plugin_archive(skill), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{skill_id}.zip"'})  # fmt: skip


def available() -> bool:
    return bool(config.plugin_server and Path(config.tls_cert_file).is_file() and Path(config.tls_key_file).is_file())


class _EmbeddedServer(uvicorn.Server):
    """Runs inside the main server's event loop, so it must leave signal handling to the main server."""

    @contextlib.contextmanager
    def capture_signals(self):
        yield

    def install_signal_handlers(self) -> None:
        pass


async def start() -> tuple[uvicorn.Server, asyncio.Task] | None:
    if not available():
        return None
    server = _EmbeddedServer(uvicorn.Config(
        plugin_app, host="127.0.0.1", port=config.plugin_https_port, log_level="warning",
        ssl_certfile=config.tls_cert_file, ssl_keyfile=config.tls_key_file,
    ))  # fmt: skip
    task = asyncio.create_task(server.serve())
    await asyncio.sleep(0.2)
    if task.done():  # e.g. port already in use
        log.warning("skill plugin HTTPS server did not start: %s", task.exception())
        return None
    log.info("skill plugins served at %s", config.plugin_base_url)
    return server, task


async def stop(handle: tuple[uvicorn.Server, asyncio.Task] | None) -> None:
    if handle:
        server, task = handle
        server.should_exit = True
        with contextlib.suppress(Exception):
            await asyncio.wait_for(task, 5)
