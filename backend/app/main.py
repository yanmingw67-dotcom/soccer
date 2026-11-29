from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from backend.app.api.health import mount_readiness, router
from backend.app.api.history import mount_history
from backend.app.api.research import mount_research
from backend.app.config.settings import Settings
from backend.app.db.connection import build_engine


def create_app(settings: Settings | None = None) -> FastAPI:
    engine = build_engine(settings or Settings())

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            engine.dispose()

    app = FastAPI(title="Football Research Agent", lifespan=lifespan)
    app.include_router(router)
    app.include_router(mount_readiness(engine))
    app.include_router(mount_history(engine))
    app.include_router(mount_research(engine))
    return app
