"""Namespace-bound display queries. These routes are unavailable to the Agent."""

from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import Engine

from backend.app.db.history import one, rows
from backend.app.ingest.contracts import InputError, Namespace, json_hash
from backend.app.p3.feeds import LOTTERY_FRESH

LOTTERY_LATEST = """
    SELECT DISTINCT ON (o.source,o.external_key) o.*
    FROM fra.p3_observations o JOIN fra.p3_sources s USING(namespace,source)
    WHERE o.namespace=:ns AND o.kind='LOTTERY' AND s.enabled
      AND o.observed_at<=:point AND o.available_at<=:point
    ORDER BY o.source,o.external_key,o.observed_at DESC,o.id DESC
"""
LOTTERY_CURRENT = f"""
    SELECT o.* FROM ({LOTTERY_LATEST}) o
    JOIN fra.p3_sources s USING(namespace,source) WHERE true {LOTTERY_FRESH}
"""
LINK = """
    LEFT JOIN LATERAL (
        SELECT state,match_id,actor,reason,candidates,created_at FROM fra.p3_links l
        WHERE (l.namespace,l.source,l.external_key)=(o.namespace,o.source,o.external_key)
          AND l.created_at<=:point ORDER BY id DESC LIMIT 1
    ) l ON true
"""


def lottery(
    engine: Engine, ns: Namespace, day: date | None, limit: int, offset: int,
) -> list[dict[str, Any]]:
    with engine.connect() as conn:
        point = conn.exec_driver_sql("SELECT clock_timestamp()").scalar_one()
        return [dict(row) for row in rows(conn, f"""
            SELECT o.source,o.external_key,o.observed_at,o.body,l.state,l.match_id,
              l.actor,l.reason,l.candidates,l.created_at AS linked_at,
              EXISTS(SELECT 1 FROM ({LOTTERY_CURRENT}) f WHERE f.id=o.id)
                AND o.body->>'sale'='OPEN'
                AND o.body->>'status'='SCHEDULED'
                AND (o.body->>'kickoff')::timestamptz>:point
                AND COALESCE((o.body->>'sales_start')::timestamptz<=:point,true)
                AND COALESCE((o.body->>'sales_end')::timestamptz>:point,true)
                AS current_confirmed
            FROM ({LOTTERY_LATEST}) o {LINK}
            WHERE (CAST(:day AS text) IS NULL OR o.body->>'business_date'=:day)
            ORDER BY o.body->>'business_date' DESC,o.body->>'official_number',o.external_key
            LIMIT :limit OFFSET :offset
        """, ns=ns, point=point, day=day.isoformat() if day else None,
            limit=limit, offset=offset)]


def matches(
    engine: Engine, ns: Namespace, day: date | None, limit: int, offset: int,
    buffer_minutes: int,
) -> list[dict[str, Any]]:
    with engine.connect() as conn:
        return [dict(row) for row in rows(conn, """
            SELECT m.id,h.name AS home,a.name AS away,c.competition_key AS competition,
                   r.local_date,r.kickoff_utc AS kickoff,r.status,
                   r.kickoff_utc - (:buffer * interval '1 minute') AS deadline,
                   r.status='SCHEDULED' AND r.available_at<=clock_timestamp()
                    AND r.observed_at<=clock_timestamp()
                    AND r.kickoff_utc - (:buffer * interval '1 minute') > clock_timestamp()
                    AS eligible
            FROM fra.matches m
            JOIN fra.competitions c ON (c.namespace,c.id)=(m.namespace,m.competition_id)
            JOIN fra.teams h ON (h.namespace,h.id)=(m.namespace,m.home_id)
            JOIN fra.teams a ON (a.namespace,a.id)=(m.namespace,m.away_id)
            JOIN LATERAL (
                SELECT * FROM fra.match_revisions r WHERE r.namespace=m.namespace
                AND r.match_id=m.id ORDER BY r.revision DESC LIMIT 1
            ) r ON true
            WHERE m.namespace=:ns
              AND (CAST(:day AS date) IS NULL
                  OR (r.kickoff_utc AT TIME ZONE 'Asia/Shanghai')::date=:day)
              AND (CAST(:day AS date) IS NOT NULL OR r.kickoff_utc > clock_timestamp())
            ORDER BY r.kickoff_utc NULLS LAST,m.id LIMIT :limit OFFSET :offset
        """, ns=ns, day=day, limit=limit, offset=offset, buffer=buffer_minutes)]


def report(engine: Engine, ns: Namespace, identifier: UUID) -> dict[str, Any]:
    with engine.connect() as conn:
        result = one(conn, """
            SELECT * FROM fra.p3_reports WHERE namespace=:ns AND item_id=:id
        """, ns=ns, id=identifier)
        if not result:
            raise InputError("P3_REPORT_UNKNOWN")
        if json_hash(result["body"]) != result["sha256"]:
            raise InputError("P3_REPORT_INTEGRITY")
        return dict(result)


def reports(
    engine: Engine, ns: Namespace, match: UUID | None, competition: str | None,
    since: date | None, model: str | None, limit: int, offset: int,
) -> list[dict[str, Any]]:
    with engine.connect() as conn:
        return [dict(row) for row in rows(conn, """
            SELECT item_id,match_id,cutoff,created_at,sha256,namespace,
                   body->>'status' AS status,body->>'competition' AS competition,
                   body->'teams' AS teams
            FROM fra.p3_reports WHERE namespace=:ns
             AND (CAST(:match AS uuid) IS NULL OR match_id=:match)
             AND (CAST(:competition AS text) IS NULL OR body->>'competition'=:competition)
             AND (CAST(:since AS date) IS NULL
                  OR (cutoff AT TIME ZONE 'Asia/Shanghai')::date>=:since)
             AND (CAST(:model AS text) IS NULL OR jsonb_exists(body->'predictions',:model))
            ORDER BY created_at DESC,item_id LIMIT :limit OFFSET :offset
        """, ns=ns, match=match, competition=competition, since=since, model=model,
            limit=limit, offset=offset)]
