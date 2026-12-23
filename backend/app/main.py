import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app import db
from app.api import a2a, agents, guards, ontology, settings, skills, tasks
from app.config import config
from app.services.errors import Conflict, Invalid, NotFound

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("agent_factory")


@asynccontextmanager
async def lifespan(app: FastAPI):
    if db.engine is None:
        db.init_engine()
    await db.create_all()
    config.workspace_dir.mkdir(parents=True, exist_ok=True)
    config.shared_dir.mkdir(parents=True, exist_ok=True)
    async with db.SessionLocal() as session:
        if config.seed:
            from app.seed import seed

            await seed(session)
        from app.services.agents import ensure_embeddings

        # Orchestrations live in this process; anything unfinished from a previous run can't resume.
        from sqlalchemy import update

        from app.models import Task

        await session.execute(
            update(Task)
            .where(Task.status.not_in(["completed", "failed", "rejected", "cancelled", "blocked"]))
            .values(status="failed", error="interrupted by server restart", approval=None)
        )
        await session.commit()
        n = await ensure_embeddings(session)
        if n:
            log.info("re-embedded %d agents", n)
    from app import plugin_server
    from app.services.github_sync import github_sync
    from app.services.proxy_sync import proxy_sync

    plugins = await plugin_server.start()  # https skill plugin downloads, if a certificate is present
    proxy_sync.schedule(proxy_sync.reconcile())  # publish skills, plugins and agents to the LiteLLM Proxy, if configured
    github_sync.schedule(github_sync.sync())  # and agents to the GitHub agent repo, if configured
    yield
    from app.observability.langfuse_tracer import tracer

    await tracer.aclose()  # send any traces still buffered
    await plugin_server.stop(plugins)
    from app.ax.actors import pool as actor_pool

    await actor_pool.shutdown()
    with contextlib.suppress(TimeoutError):  # don't hang shutdown on an unreachable proxy
        await asyncio.wait_for(proxy_sync.drain(), 10)
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(github_sync.drain(), 20)
    from app.services.tasks import manager

    await manager.shutdown()


def create_app() -> FastAPI:
    app = FastAPI(title="Agent Factory", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware, allow_origins=config.cors_origins, allow_methods=["*"], allow_headers=["*"]
    )

    @app.exception_handler(NotFound)
    async def _nf(_: Request, e: NotFound):
        return JSONResponse({"detail": str(e)}, status_code=404)

    @app.exception_handler(Conflict)
    async def _cf(_: Request, e: Conflict):
        return JSONResponse({"detail": str(e)}, status_code=409)

    @app.exception_handler(Invalid)
    async def _iv(_: Request, e: Invalid):
        return JSONResponse({"detail": str(e)}, status_code=422)

    @app.get("/api/health")
    async def health():
        return {"status": "ok"}

    app.include_router(skills.router)
    app.include_router(agents.router)
    app.include_router(settings.router)
    app.include_router(tasks.router)
    app.include_router(guards.router)
    app.include_router(a2a.router)
    app.include_router(ontology.router)
    return app


app = create_app()
