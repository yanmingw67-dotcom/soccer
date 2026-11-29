from typing import Any
from uuid import UUID

from sqlalchemy import Engine

from backend.app.db.history import one, rows
from backend.app.features.pit import PROVENANCE, REFS
from backend.app.ingest.contracts import InputError, Namespace

LISTS = {
    "sources": """
        SELECT id,namespace,source_key,name,terms_status,terms_ref,verified_at,allowed_use,
               coverage,enabled FROM fra.data_sources WHERE namespace=:ns
          AND (CAST(:source AS text) IS NULL OR source_key=:source)
        ORDER BY source_key,id LIMIT :limit OFFSET :offset
    """,
    "quality": """
        SELECT q.id,q.batch_id,q.generated_at,q.snapshot_sha,b.state,q.report
        FROM fra.quality_reports q JOIN fra.import_batches b
            ON (b.namespace,b.id)=(q.namespace,q.batch_id)
        WHERE q.namespace=:ns AND (CAST(:source AS text) IS NULL OR q.report->>'source_key'=:source)
        ORDER BY q.generated_at DESC,q.id LIMIT :limit OFFSET :offset
    """,
    "matches": """
        SELECT m.id,m.namespace,c.competition_key,s.season_key,m.home_id,m.away_id,
               h.name AS home,a.name AS away,v.local_date,v.kickoff_utc,v.status,v.time_precision
        FROM fra.matches m
        JOIN fra.competitions c ON (c.namespace,c.id)=(m.namespace,m.competition_id)
        JOIN fra.seasons s ON (s.namespace,s.id)=(m.namespace,m.season_id)
        JOIN fra.teams h ON (h.namespace,h.id)=(m.namespace,m.home_id)
        JOIN fra.teams a ON (a.namespace,a.id)=(m.namespace,m.away_id)
        JOIN LATERAL (
            SELECT local_date,kickoff_utc,status,time_precision FROM fra.match_revisions
            WHERE namespace=m.namespace AND match_id=m.id ORDER BY revision DESC LIMIT 1
        ) v ON true
        WHERE m.namespace=:ns AND (CAST(:league AS text) IS NULL OR c.competition_key=:league)
          AND (CAST(:season AS text) IS NULL OR s.season_key=:season)
          AND (CAST(:status AS text) IS NULL OR v.status=:status)
        ORDER BY v.local_date,m.id LIMIT :limit OFFSET :offset
    """,
}


def listing(
    engine: Engine,
    kind: str,
    namespace: Namespace = Namespace.REAL,
    limit: int = 50,
    offset: int = 0,
    *,
    source: str | None = None,
    league: str | None = None,
    season: str | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    if not 1 <= limit <= 100 or not 0 <= offset <= 100_000:
        raise InputError("INVALID_PAGE")
    with engine.connect() as conn:
        result = rows(
            conn,
            LISTS[kind],
            ns=namespace,
            limit=limit + 1,
            offset=offset,
            source=source,
            league=league,
            season=season,
            status=status,
        )
    return {
        "namespace": namespace,
        "items": [dict(row) for row in result[:limit]],
        "limit": limit,
        "offset": offset,
        "next_offset": offset + limit if len(result) > limit else None,
    }


def inspect_match(
    engine: Engine,
    match_id: UUID,
    namespace: Namespace = Namespace.REAL,
) -> dict[str, Any]:
    params = {"ns": namespace, "match": match_id}
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
        match = one(
            conn,
            """
            SELECT m.*,c.competition_key,s.season_key,h.name AS home,a.name AS away
            FROM fra.matches m
            JOIN fra.competitions c ON (c.namespace,c.id)=(m.namespace,m.competition_id)
            JOIN fra.seasons s ON (s.namespace,s.id)=(m.namespace,m.season_id)
            JOIN fra.teams h ON (h.namespace,h.id)=(m.namespace,m.home_id)
            JOIN fra.teams a ON (a.namespace,a.id)=(m.namespace,m.away_id)
            WHERE m.namespace=:ns AND m.id=:match
        """,
            **params,
        )
        if match is None:
            raise InputError("MATCH_NOT_FOUND")
        history = {
            key: [
                dict(row)
                for row in rows(
                    conn,
                    f"""
                SELECT v.*,{REFS},a.byte_size FROM fra.{table} v {PROVENANCE}
                WHERE v.namespace=:ns AND v.match_id=:match ORDER BY v.revision
            """,
                    **params,
                )
            ]
            for key, table in (("schedule", "match_revisions"), ("results", "match_results"))
        }
        links = rows(
            conn,
            """
            SELECT l.source_match_key,l.strategy,s.source_key FROM fra.match_source_links l
            JOIN fra.data_sources s ON (s.namespace,s.id)=(l.namespace,l.source_id)
            WHERE l.namespace=:ns AND l.match_id=:match ORDER BY s.source_key
        """,
            **params,
        )
    return {**match, **history, "source_links": [dict(link) for link in links]}
