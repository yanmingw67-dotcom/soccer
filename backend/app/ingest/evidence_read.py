from collections import Counter, defaultdict
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import Engine
from sqlalchemy.engine import RowMapping

from backend.app.db.history import rows
from backend.app.db.history_evidence import D2_NOT_EXCLUDED, RESULT_VERSIONS, SCHEDULE_VERSIONS
from backend.app.features.pit import PROVENANCE, select_visible
from backend.app.ingest.contracts import InputError, Namespace, date_cutoff


def inspect_evidence(engine: Engine, namespace: Namespace, match_id: UUID) -> dict[str, Any]:
    with engine.connect() as conn:
        found = rows(
            conn,
            """
            SELECT * FROM fra.historical_evidence WHERE namespace=:ns AND match_id=:match
            ORDER BY observed_at,id
        """,
            ns=namespace,
            match=match_id,
        )
    return {"namespace": namespace, "match_id": match_id, "evidence": [dict(row) for row in found]}


MATCHES = """
    SELECT m.id AS match_id,s.season_key,r.id AS result_id,r.status,
           CASE WHEN r.id IS NULL THEN sr.local_date ELSE r.local_date END AS local_date,
           CASE WHEN r.id IS NULL THEN sr.kickoff_utc ELSE r.kickoff_utc END AS kickoff_utc,
           CASE WHEN r.id IS NULL THEN sr.source_timezone ELSE r.source_timezone END
                AS source_timezone
    FROM fra.matches m
    JOIN fra.competitions c ON (c.namespace,c.id)=(m.namespace,m.competition_id)
    JOIN fra.seasons s ON (s.namespace,s.id)=(m.namespace,m.season_id)
    LEFT JOIN LATERAL (
         SELECT * FROM fra.match_results WHERE namespace=m.namespace AND match_id=m.id
         ORDER BY revision DESC LIMIT 1
    ) r ON true
    LEFT JOIN LATERAL (
         SELECT * FROM fra.match_revisions WHERE namespace=m.namespace AND match_id=m.id
         ORDER BY revision DESC LIMIT 1
    ) sr ON true
    WHERE m.namespace=:ns AND c.competition_key=:league
    ORDER BY s.season_key,m.id
"""
SCHEDULE_KEYS = ("local_date", "source_timezone", "kickoff_utc", "status", "venue", "neutral")


def coverage(engine: Engine, namespace: Namespace, competition: str) -> dict[str, Any]:
    params: dict[str, Any] = {"ns": namespace, "league": competition}
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
        matches = rows(conn, MATCHES, **params)
        params["match_ids"] = [match["match_id"] for match in matches]
        schedules = rows(
            conn,
            f"""
            SELECT v.* FROM ({SCHEDULE_VERSIONS}) v {PROVENANCE}
            WHERE v.namespace=:ns AND v.available_at IS NOT NULL
              AND v.match_id=ANY(CAST(:match_ids AS uuid[]))
            ORDER BY v.available_at DESC,v.observed_at,v.id
        """,
            **params,
        )
        results = rows(
            conn,
            f"""
            SELECT v.*,COALESCE(e.result_id,v.id) AS original_result_id
            FROM ({RESULT_VERSIONS}) v {PROVENANCE}
            LEFT JOIN fra.historical_evidence e ON e.namespace=v.namespace AND e.id=v.id
            WHERE v.namespace=:ns AND v.available_at IS NOT NULL AND v.status='FINISHED'
              AND v.match_id=ANY(CAST(:match_ids AS uuid[]))
              AND (v.availability_basis <> 'CONSERVATIVE_ASSUMPTION' OR ({D2_NOT_EXCLUDED}))
            ORDER BY v.available_at DESC,v.observed_at,v.id
        """,
            **params,
        )
        exclusions = rows(
            conn,
            """
            SELECT match_id,payload->>'reason' AS reason FROM fra.historical_evidence
            WHERE namespace=:ns AND kind='EXCLUSION'
              AND match_id=ANY(CAST(:match_ids AS uuid[])) ORDER BY id
        """,
            **params,
        )

    schedule_by_match: defaultdict[UUID, list[RowMapping]] = defaultdict(list)
    result_by_original: defaultdict[UUID, list[RowMapping]] = defaultdict(list)
    reasons: defaultdict[UUID, set[str]] = defaultdict(set)
    for row in schedules:
        schedule_by_match[row["match_id"]].append(row)
    for row in results:
        result_by_original[row["original_result_id"]].append(row)
    for row in exclusions:
        reasons[row["match_id"]].add(row["reason"])

    fields = (
        "matches",
        "normal_finish",
        "historical_targets",
        "missing_target_schedule",
        "strict_result",
        "d_plus_2_result",
        "strict_or_d_plus_2_result",
        "missing_result_time_evidence",
        "not_regulation_finished",
    )
    season_counts: defaultdict[str, Counter[str]] = defaultdict(
        lambda: Counter(dict.fromkeys(fields, 0))
    )
    targets: list[dict[str, Any]] = []
    for match in matches:
        counts = season_counts[match["season_key"]]
        counts["matches"] += 1
        match_id = match["match_id"]
        kickoff = match["kickoff_utc"]
        boundary = None
        known = None
        if match["local_date"] is not None:
            boundary = kickoff or date_cutoff(match["local_date"], match["source_timezone"])
            try:
                known = select_visible(
                    [r for r in schedule_by_match[match_id] if r["available_at"] <= boundary],
                    SCHEDULE_KEYS,
                )
            except InputError:
                pass
        if (
            known
            and known["status"] == "SCHEDULED"
            and (known["local_date"], known["kickoff_utc"]) == (match["local_date"], kickoff)
        ):
            counts["historical_targets"] += 1
            targets.append(
                {
                    "season": match["season_key"],
                    "match_id": match_id,
                    "cutoff": boundary,
                    "schedule_ref": known["id"],
                    "schedule_basis": known["availability_basis"],
                }
            )
        else:
            counts["missing_target_schedule"] += 1

        if match["status"] != "FINISHED":
            counts["not_regulation_finished"] += 1
            continue
        assert boundary is not None
        counts["normal_finish"] += 1
        strict = conservative = False
        for record in result_by_original[match["result_id"]]:
            at = record["available_at"]
            if (
                (record["event_at"] is not None and at < record["event_at"])
                or (kickoff is not None and at < kickoff + timedelta(minutes=90))
                or (kickoff is None and at <= boundary)
            ):
                continue
            if record["availability_basis"] != "CONSERVATIVE_ASSUMPTION":
                strict = True
            elif not reasons[match_id]:
                conservative = True
        counts["strict_result"] += int(strict)
        counts["d_plus_2_result"] += int(conservative)
        counts["strict_or_d_plus_2_result"] += int(strict or conservative)
        if not strict and not conservative:
            counts["missing_result_time_evidence"] += 1
        for reason in sorted(reasons[match_id]):
            counts[f"exclusion_{reason.lower()}"] += 1

    return {
        "namespace": namespace,
        "competition": competition,
        "seasons": dict(season_counts),
        "targets": targets,
    }
