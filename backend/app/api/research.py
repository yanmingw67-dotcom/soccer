from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from sqlalchemy import Engine

from backend.app.api.history import Offset, PageSize
from backend.app.db.history import rows
from backend.app.ingest.contracts import InputError, Namespace
from backend.app.registry.research import Table, inspect

Resource = Literal["models", "predictions", "backtests"]
TABLES: dict[Resource, Table] = {
    "models": "model_versions",
    "predictions": "predictions",
    "backtests": "backtest_runs",
}


def mount_research(engine: Engine) -> APIRouter:
    router = APIRouter(prefix="/api/v1/research")

    @router.get("/{resource}")
    def listing(resource: Resource, limit: PageSize = 50, offset: Offset = 0) -> dict[str, Any]:
        table = TABLES[resource]
        with engine.connect() as conn:
            entries = rows(
                conn,
                f"""
                SELECT id, sha256, created_at FROM fra.{table} WHERE namespace='REAL'
                ORDER BY created_at DESC, id LIMIT :limit OFFSET :offset
            """,
                limit=limit,
                offset=offset,
            )
        return {"items": [dict(row) for row in entries], "limit": limit, "offset": offset}

    @router.get("/{resource}/{identifier}")
    def detail(resource: Resource, identifier: UUID) -> dict[str, Any]:
        try:
            return inspect(engine, TABLES[resource], Namespace.REAL, identifier)
        except InputError as error:
            status = 404 if error.code == "ARTIFACT_NOT_FOUND" else 500
            raise HTTPException(status_code=status, detail={"error_code": error.code}) from None

    return router
