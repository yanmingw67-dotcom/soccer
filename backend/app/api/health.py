import logging

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from backend.app.db.history import API_READINESS, SCHEMA_HEAD

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/health/live")
def live() -> dict[str, str]:
    return {"status": "live"}


def mount_readiness(engine: Engine) -> APIRouter:
    readiness = APIRouter()

    @readiness.get(
        "/health/ready",
        response_model=None,
        responses={503: {"description": "Database unavailable"}},
    )
    def ready() -> dict[str, str] | JSONResponse:
        try:
            with engine.connect() as connection:
                ready = connection.execute(text(API_READINESS), {"head": SCHEMA_HEAD}).scalar()
                if ready is not True:
                    logger.warning("schema_not_ready")
                    return JSONResponse(status_code=503, content={"status": "not_ready"})
        except SQLAlchemyError:
            logger.warning("database_unavailable")
            return JSONResponse(status_code=503, content={"status": "not_ready"})
        return {"status": "ready"}

    return readiness
