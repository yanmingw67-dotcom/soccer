"""Authenticated single-user workbench. Its token never grants data preparation or tools."""

from datetime import date
from secrets import compare_digest
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import Field
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from backend.app.api.history import Offset, PageSize
from backend.app.db.history import one, rows
from backend.app.ingest.contracts import Contract, InputError, Key, Namespace
from backend.app.p3 import jobs, read
from backend.app.p3.config import P3Settings
from backend.app.p3.sources import review_link
from backend.app.registry.research import read as read_artifact


class LinkReview(Contract):
    source: Key
    external_key: str = Field(min_length=1, max_length=140)
    match_id: UUID | None
    reason: str = Field(min_length=5, max_length=300)


def mount_p3(
    engine: Engine, config: P3Settings, history: Engine | None = None,
) -> APIRouter:
    def guard(request: Request) -> None:
        token = config.web_token
        if token is None:
            raise HTTPException(503, detail={"error_code": "P3_WORKBENCH_DISABLED"})
        supplied = request.headers.get("authorization", "").encode()
        if not compare_digest(supplied, b"Bearer " + token.get_secret_value().encode()):
            raise HTTPException(401, detail={"error_code": "P3_AUTH_REQUIRED"})
        if request.method != "GET" and request.headers.get("origin") != config.origin:
            raise HTTPException(403, detail={"error_code": "P3_ORIGIN_DENIED"})

    router = APIRouter(prefix="/api/v1", dependencies=[Depends(guard)])
    ns = config.namespace

    @router.get("/p3/matches")
    def matches(
        day: date | None = None, limit: PageSize = 50, offset: Offset = 0,
    ) -> dict[str, Any]:
        return {"items": read.matches(history or engine, ns, day, limit, offset,
                                      config.buffer_minutes), "namespace": ns}

    @router.get("/lottery/events")
    def lottery(
        day: date | None = None, limit: PageSize = 50, offset: Offset = 0,
    ) -> dict[str, Any]:
        return {"items": read.lottery(engine, ns, day, limit, offset), "namespace": ns}

    @router.post("/lottery/review", status_code=204)
    def review(body: LinkReview) -> None:
        with engine.begin() as conn:
            review_link(conn, ns, body.source, body.external_key, body.match_id, body.reason)

    @router.get("/jobs")
    def list_jobs(limit: PageSize = 50, offset: Offset = 0) -> dict[str, Any]:
        with engine.connect() as conn:
            found = rows(conn, """
                SELECT id,kind,state,created_at FROM fra.p3_jobs WHERE namespace=:ns
                ORDER BY created_at DESC,id LIMIT :limit OFFSET :offset
            """, ns=ns, limit=limit, offset=offset)
            return {"items": [dict(row) for row in found]}

    @router.post("/jobs", status_code=202)
    def submit(body: jobs.JobSubmission) -> dict[str, UUID]:
        if body.idempotency_key.startswith(("daily-", "refresh-")):
            raise HTTPException(403, detail={"error_code": "P3_RESERVED_IDEMPOTENCY_KEY"})
        return {"id": jobs.create_job(engine, config, body)}

    @router.get("/jobs/{identifier}")
    def get_job(identifier: UUID) -> dict[str, Any]:
        return jobs.detail(engine, config, identifier)

    @router.post("/jobs/{identifier}/{action}", status_code=204)
    def action(identifier: UUID, action: Literal["retry", "cancel"]) -> None:
        jobs.change_job(engine, config, identifier, retry=action == "retry")

    @router.get("/p3/runs")
    def archive(
        match: UUID | None = None, competition: Key | None = None, since: date | None = None,
        model: Literal["B0", "B1", "B2"] | None = None, limit: PageSize = 50, offset: Offset = 0,
    ) -> dict[str, Any]:
        return {"items": read.reports(engine, ns, match, competition, since, model, limit, offset)}

    @router.get("/p3/replay-predictions")
    def replay(
        match: UUID | None = None, competition: Key | None = None, since: date | None = None,
        model: Literal["B0", "B1", "B2"] | None = None, limit: PageSize = 50, offset: Offset = 0,
    ) -> dict[str, Any]:
        if ns != Namespace.REAL:
            return {"items": []}
        with engine.connect() as conn:
            data = rows(conn, """
                SELECT p.id,p.match_id,p.cutoff,p.family,p.sha256,c.competition_key AS competition,
                       h.name AS home,a.name AS away
                FROM fra.predictions p
                JOIN fra.matches m ON (m.namespace,m.id)=(p.namespace,p.match_id)
                JOIN fra.competitions c ON (c.namespace,c.id)=(m.namespace,m.competition_id)
                JOIN fra.teams h ON (h.namespace,h.id)=(m.namespace,m.home_id)
                JOIN fra.teams a ON (a.namespace,a.id)=(m.namespace,m.away_id)
                WHERE p.namespace='REAL' AND NOT EXISTS (
                  SELECT 1 FROM fra.p3_proofs pr WHERE pr.snapshot_id=p.snapshot_id
                )
                 AND (CAST(:match AS uuid) IS NULL OR p.match_id=:match)
                 AND (CAST(:competition AS text) IS NULL OR c.competition_key=:competition)
                 AND (CAST(:since AS date) IS NULL
                      OR (p.cutoff AT TIME ZONE 'Asia/Shanghai')::date>=:since)
                 AND (CAST(:model AS text) IS NULL OR p.family=:model)
                ORDER BY p.cutoff DESC,p.id LIMIT :limit OFFSET :offset
            """, match=match, competition=competition, since=since,
                model=model, limit=limit, offset=offset)
        return {"items": [dict(row) for row in data]}

    @router.get("/p3/replay-predictions/{identifier}")
    def replay_detail(identifier: UUID) -> dict[str, Any]:
        if ns != Namespace.REAL:
            raise InputError("P3_REPORT_UNKNOWN")
        with engine.connect() as conn:
            prediction = read_artifact(conn, "predictions", ns, identifier)
            if one(conn, "SELECT snapshot_id FROM fra.p3_proofs WHERE snapshot_id=:id",
                   id=prediction["snapshot_id"]):
                raise InputError("P3_REPORT_UNKNOWN")
            model = read_artifact(conn, "model_versions", ns, prediction["model_id"])
            stats = model["content"]["payload"]
            payload = prediction["content"]["payload"]
            scoring = rows(conn, """
                SELECT id,as_of,result_id,content->'payload'->'metrics' AS metrics
                FROM fra.evaluations WHERE namespace='REAL' AND prediction_id=:id
                ORDER BY as_of DESC,id LIMIT 10
            """, id=identifier)
        return {"id": identifier, "family": prediction["family"], "cutoff": prediction["cutoff"],
                "sha256": prediction["sha256"], "mode": "HISTORICAL_REPLAY",
                "baseline": {**payload, "prediction_id": identifier,
                             "effective_family": stats["effective_family"],
                             "parameters_sha256": stats["parameters_sha256"],
                             "cold_start": stats["cold_start"]},
                "scores": [dict(row) for row in scoring]}

    @router.get("/research/runs/{identifier}")
    def report(identifier: UUID) -> dict[str, Any]:
        return read.report(engine, ns, identifier)

    @router.get("/sources/status")
    def status() -> dict[str, Any]:
        with engine.connect() as conn:
            found = rows(conn, """
                SELECT s.source,s.kind,s.enabled,s.connected,s.llm_allowed,
                  s.last_seen AS last_observed,s.last_error,s.last_failure,s.freshness_seconds,
                  s.last_seen > clock_timestamp()-s.freshness_seconds*interval '1 second'
                    AND s.last_error IS NULL AS fresh
                FROM fra.p3_sources s WHERE s.namespace=:ns ORDER BY s.source LIMIT 200
            """, ns=ns)
            usage = one(conn, """
                SELECT count(*) AS calls,
                  COALESCE(sum(a.input_tokens),0) AS input_tokens,
                  COALESCE(sum(a.output_tokens),0) AS output_tokens,
                  count(*) FILTER (WHERE a.input_tokens IS NULL OR a.output_tokens IS NULL)
                    AS usage_unknown,
                  COALESCE(sum(a.reserved_cost_micros),0) AS reserved_cost_micros
                FROM fra.p3_attempts a JOIN fra.p3_items i ON i.id=a.item_id
                JOIN fra.p3_jobs j ON j.id=i.job_id
                WHERE j.namespace=:ns AND a.at>=date_trunc('day',clock_timestamp(),'Asia/Shanghai')
            """, ns=ns)
        return {"items": [dict(row) for row in found], "namespace": ns,
                "provider": "FAKE" if ns != Namespace.REAL else (
                    "ENABLED" if config.model_enabled else "DISABLED"
                ), "scheduled": config.scheduled, "usage": dict(usage or {})}

    @router.get("/coverage")
    def coverage() -> dict[str, Any]:
        with engine.connect() as conn:
            listing = one(conn, f"""
                SELECT count(*) AS observed_listings,
                  count(*) FILTER(WHERE o.body->>'sale'='OPEN') AS open_observations,
                  count(*) FILTER(WHERE l.state='MATCHED') AS matched,
                  count(*) FILTER(WHERE l.state IS DISTINCT FROM 'MATCHED') AS unresolved,
                  count(*) FILTER(WHERE l.state='AMBIGUOUS') AS ambiguous,
                  min(o.body->>'business_date') AS first_business_date,
                  max(o.body->>'business_date') AS last_business_date
                FROM ({read.LOTTERY_LATEST}) o {read.LINK}
            """, ns=ns, point=conn.exec_driver_sql("SELECT clock_timestamp()").scalar_one())
        with (history or engine).connect() as conn:
            global_stats = one(conn, """
                SELECT count(*) AS known_matches,count(DISTINCT competition_id) AS competitions,
                       count(DISTINCT season_id) AS seasons
                FROM fra.matches WHERE namespace=:ns
            """, ns=ns)
        return {"lottery": dict(listing or {}), "global": dict(global_stats or {}),
                "namespace": ns, "official_denominator": None}

    return router


def input_error(_: Request, exc: Exception) -> Any:
    assert isinstance(exc, InputError)
    if exc.code.endswith("_UNKNOWN"):
        status = 404
    elif exc.code == "P3_QUEUE_FULL":
        status = 429
    elif exc.code.endswith("_INTEGRITY"):
        status = 500
    else:
        status = 409
    return JSONResponse(status_code=status, content={"detail": {"error_code": exc.code}})


def database_error(_: Request, exc: Exception) -> Any:
    assert isinstance(exc, SQLAlchemyError)
    return JSONResponse(
        status_code=503, content={"detail": {"error_code": "P3_DATABASE_UNAVAILABLE"}},
    )


def validation_error(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    fields = [{"field": list(error["loc"]), "type": error["type"]} for error in exc.errors()]
    return JSONResponse(
        status_code=422,
        content={"detail": {"error_code": "P3_INVALID_REQUEST", "fields": fields}},
    )
