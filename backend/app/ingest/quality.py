from collections import Counter
from typing import Any
from uuid import UUID

from sqlalchemy import Connection

from backend.app.db.history import rows
from backend.app.ingest.contracts import Manifest, json_hash


def summarize(
    conn: Connection,
    manifest: Manifest,
    season_id: UUID,
    batch_id: UUID,
    sha: str,
    counters: Counter[str],
) -> dict[str, Any]:
    ns = manifest.dataset_kind
    matches = rows(
        conn,
        """
        SELECT m.id,m.home_id,m.away_id,s.id AS schedule_id,s.local_date,s.time_precision,s.status,
               r.goals_home,r.goals_away,r.availability_basis,r.available_at,r.id AS result_id
        FROM fra.matches m
        JOIN LATERAL (
            SELECT * FROM fra.match_revisions s WHERE s.namespace=m.namespace AND s.match_id=m.id
            ORDER BY revision DESC LIMIT 1
        ) s ON true
        LEFT JOIN LATERAL (
            SELECT * FROM fra.match_results r WHERE r.namespace=m.namespace AND r.match_id=m.id
            ORDER BY revision DESC LIMIT 1
        ) r ON true
        WHERE m.namespace=:ns AND m.season_id=:season ORDER BY m.id
        """,
        ns=ns,
        season=season_id,
    )
    teams = {m[key] for m in matches for key in ("home_id", "away_id")}
    days = [m["local_date"] for m in matches]
    pairs = {(m["home_id"], m["away_id"]) for m in matches}
    scores = [m for m in matches if m["status"] == "FINISHED" and m["goals_home"] is not None]
    expected = manifest.expected_matches
    issues = rows(
        conn,
        """
        SELECT code,count(*) AS amount FROM fra.data_issues
        WHERE namespace=:ns AND batch_id=:batch GROUP BY code ORDER BY code
        """,
        ns=ns,
        batch=batch_id,
    )
    eligible = Counter(row["availability_basis"] for row in scores if row["available_at"])
    return {
        "version": 1,
        "namespace": ns,
        "source_key": manifest.source_key,
        "competition": manifest.competition_key,
        "season": manifest.season_key,
        "raw_sha256": sha,
        "parser_version": manifest.parser_version,
        "mapping_version": manifest.mapping_version,
        "batch_id": str(batch_id),
        "snapshot_sha256": json_hash(
            [(m["id"], m["schedule_id"], m["result_id"]) for m in matches]
        ),
        "counts": dict(counters),
        "issues": {issue["code"]: issue["amount"] for issue in issues},
        "teams": len(teams),
        "expected_matches": expected,
        "standard_matches": len(matches),
        "missing_matches": max(expected - len(matches), 0) if expected else None,
        "complete_pair_grid": bool(teams) and len(pairs) == len(teams) * (len(teams) - 1),
        "first_local_date": min(days).isoformat() if days else None,
        "last_local_date": max(days).isoformat() if days else None,
        "timezone": manifest.source_timezone,
        "score_complete": len(scores),
        "score_coverage": len(scores) / len(matches) if matches else None,
        "time_precision": dict(Counter(m["time_precision"] for m in matches)),
        "status": dict(Counter(m["status"] for m in matches)),
        "pit_results_with_availability": sum(eligible.values()),
        "pit_availability_bases": dict(eligible),
        "pit_exclusions": {
            "unknown_result_availability": len(scores) - sum(eligible.values()),
            "non_regulation_or_missing_score": len(matches) - len(scores),
        },
    }
