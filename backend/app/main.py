from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from backend.app.api.health import mount_readiness, router
from backend.app.api.history import mount_history
from backend.app.api.research import mount_research
from backend.app.config.settings import Settings
from backend.app.db.connection import build_engine
from backend.app.ingest.contracts import InputError, Namespace
from backend.app.p3.api import database_error, input_error, mount_p3, validation_error
from backend.app.p3.config import P3Settings


def create_app(
    settings: Settings | None = None, *,
    p3: P3Settings | None = None, test_history: Engine | None = None,
) -> FastAPI:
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
    p3 = p3 or P3Settings()
    app.include_router(mount_p3(engine, p3, test_history))
    app.add_exception_handler(InputError, input_error)
    app.add_exception_handler(RequestValidationError, validation_error)
    app.add_exception_handler(SQLAlchemyError, database_error)
    if p3.namespace == Namespace.REAL:
        app.include_router(mount_history(engine))
        app.include_router(mount_research(engine))
    return app
