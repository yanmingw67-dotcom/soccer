"""Coverage of the REAL archive, separate from availability and model eligibility."""

from collections import defaultdict
from typing import Any

from sqlalchemy import Engine

from backend.app.db.history import rows
from backend.app.db.history_evidence import RESULT_VERSIONS
from backend.app.ingest.contracts import Namespace
from backend.app.ingest.evidence_read import coverage


def data_coverage(
    engine: Engine, namespace: Namespace, competition: str | None = None
) -> dict[str, Any]:
    with engine.connect() as conn:
        seasons = rows(
            conn,
            """
            SELECT c.competition_key, c.country, s.season_key, s.expected_matches,
                   min(v.local_date) AS first_local_date, max(v.local_date) AS last_local_date,
                   count(m.id) AS fixtures, count(v.kickoff_utc) AS minute_precision,
                   count(*) FILTER (WHERE v.neutral IS NOT NULL AND m.id IS NOT NULL)
                      AS known_venue_flags
            FROM fra.seasons s
            JOIN fra.competitions c ON (c.namespace,c.id)=(s.namespace,s.competition_id)
            LEFT JOIN fra.matches m ON (m.namespace,m.season_id)=(s.namespace,s.id)
            LEFT JOIN LATERAL (
               SELECT local_date, kickoff_utc, neutral
               FROM fra.match_revisions r WHERE (r.namespace,r.match_id)=(m.namespace,m.id)
               ORDER BY revision DESC LIMIT 1
            ) v ON true
            WHERE s.namespace=:ns AND (CAST(:league AS text) IS NULL OR c.competition_key=:league)
            GROUP BY c.competition_key,c.country,s.season_key,s.expected_matches
            ORDER BY c.competition_key,s.season_key
        """,
            ns=namespace,
            league=competition,
        )
        lags = rows(
            conn,
            f"""
            WITH first_proofs AS (
              SELECT v.namespace,v.match_id,min(v.available_at) AS available_at
              FROM ({RESULT_VERSIONS}) v
              LEFT JOIN fra.p2_evidence_revocations ex
                  ON (ex.namespace,ex.revision_id)=(v.namespace,v.id)
              WHERE v.namespace=:ns AND v.status='FINISHED' AND v.availability_basis='PUBLISHED'
                AND ex.revision_id IS NULL
              GROUP BY v.namespace,v.match_id
            ),
            classified AS (
              SELECT c.competition_key,s.season_key, CASE
                 WHEN p.available_at IS NULL THEN 'unknown'
                 WHEN final.kickoff_utc IS NULL THEN 'publication_known_clock_unknown'
                 WHEN p.available_at-final.kickoff_utc <= interval '24 hours' THEN 'up_to_24h'
                 WHEN p.available_at-final.kickoff_utc <= interval '48 hours' THEN '24h_to_48h'
                 WHEN p.available_at-final.kickoff_utc <= interval '7 days' THEN '48h_to_7d'
                 WHEN p.available_at-final.kickoff_utc <= interval '30 days' THEN '7d_to_30d'
                 ELSE 'over_30d' END AS lag
              FROM fra.matches m
              JOIN fra.seasons s ON (s.namespace,s.id)=(m.namespace,m.season_id)
              JOIN fra.competitions c ON (c.namespace,c.id)=(m.namespace,m.competition_id)
              JOIN LATERAL (
                 SELECT kickoff_utc,status FROM fra.match_results r
                 WHERE (r.namespace,r.match_id)=(m.namespace,m.id)
                 ORDER BY revision DESC LIMIT 1
              ) final ON final.status='FINISHED'
              LEFT JOIN first_proofs p ON (p.namespace,p.match_id)=(m.namespace,m.id)
              WHERE m.namespace=:ns AND (CAST(:league AS text) IS NULL OR c.competition_key=:league)
            )
            SELECT competition_key,season_key,lag,count(*) AS n FROM classified
            GROUP BY competition_key,season_key,lag ORDER BY competition_key,season_key,lag
        """,
            ns=namespace,
            league=competition,
        )
    lag_map: defaultdict[tuple[str, str], dict[str, int]] = defaultdict(dict)
    for entry in lags:
        lag_map[(entry["competition_key"], entry["season_key"])][entry["lag"]] = entry["n"]
    competitions = sorted({row["competition_key"] for row in seasons})
    counts = {league: coverage(engine, namespace, league)["seasons"] for league in competitions}
    records = []
    for row in seasons:
        league, season = row["competition_key"], row["season_key"]
        findings = counts[league].get(season, {})
        expected = row["expected_matches"]
        records.append(
            dict(
                row,
                **findings,
                missing_fixtures=max(0, expected - row["fixtures"]) if expected else None,
                publication_lag_from_kickoff=lag_map[league, season],
            )
        )
    return {
        "namespace": namespace,
        "competitions": competitions,
        "seasons": records,
        "archived_fixtures": sum(row["fixtures"] for row in records),
        "regulation_scores": sum(row.get("normal_finish", 0) for row in records),
        "strict_publication_upper_bounds": sum(row.get("strict_result", 0) for row in records),
        "d_plus_2_candidates": sum(row.get("d_plus_2_result", 0) for row in records),
        "historical_targets": sum(row.get("historical_targets", 0) for row in records),
    }
