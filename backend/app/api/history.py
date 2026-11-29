from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import Engine

from backend.app.db.history_read import inspect_match, listing
from backend.app.ingest.contracts import InputError, Status

PageSize = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=100_000)]
Filter = Annotated[str | None, Query(pattern=r"^[a-z0-9][a-z0-9_-]{0,79}$")]


def mount_history(engine: Engine) -> APIRouter:
    router = APIRouter(prefix="/api/v1")

    @router.get("/data-sources")
    def sources(limit: PageSize = 50, offset: Offset = 0, source: Filter = None) -> dict[str, Any]:
        return listing(engine, "sources", limit=limit, offset=offset, source=source)

    @router.get("/data-quality")
    def quality(limit: PageSize = 50, offset: Offset = 0, source: Filter = None) -> dict[str, Any]:
        return listing(engine, "quality", limit=limit, offset=offset, source=source)

    @router.get("/matches")
    def matches(
        limit: PageSize = 50,
        offset: Offset = 0,
        league: Filter = None,
        season: Filter = None,
        status: Status | None = None,
    ) -> dict[str, Any]:
        return listing(
            engine,
            "matches",
            limit=limit,
            offset=offset,
            league=league,
            season=season,
            status=status,
        )

    @router.get("/matches/{match_id}")
    def match(match_id: UUID) -> dict[str, Any]:
        try:
            return inspect_match(engine, match_id)
        except InputError as exc:
            raise HTTPException(status_code=404, detail={"error_code": exc.code}) from None

    return router
