from collections import Counter, defaultdict
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import Field, field_validator
from sqlalchemy import Engine
from sqlalchemy.engine import RowMapping

from backend.app.db.history import one, rows
from backend.app.db.history_evidence import D2_NOT_EXCLUDED, RESULT_VERSIONS, SCHEDULE_VERSIONS
from backend.app.ingest.contracts import (
    POLICY_VERSION,
    Contract,
    InputError,
    Key,
    Namespace,
    date_cutoff,
    json_hash,
    utc,
)

STRICT_POLICY: Literal["p1-strict-v1"] = "p1-strict-v1"
EXCLUDED_FIELDS = ("post_match_xg", "closing_odds", "lineup", "post_match_shots", "half_time_score")
ALLOWED_MODES = ("HISTORICAL_REPLAY", "LIVE")

PROVENANCE = """
    JOIN fra.raw_records raw ON (raw.namespace,raw.id)=(v.namespace,v.raw_id)
    JOIN fra.import_batches b ON (b.namespace,b.id)=(raw.namespace,raw.batch_id)
    JOIN fra.raw_artifacts a ON (a.namespace,a.id)=(b.namespace,b.artifact_id)
    JOIN fra.data_sources src ON (src.namespace,src.id)=(a.namespace,a.source_id)
"""
REFS = "raw.line_number,raw.line_hash,a.sha256,src.source_key"
RESULT_FIELDS = (
    "id",
    "match_id",
    "revision",
    "raw_id",
    "competition_id",
    "home_id",
    "away_id",
    "local_date",
    "source_timezone",
    "kickoff_utc",
    "goals_home",
    "goals_away",
    "status",
    "event_at",
    "available_at",
    "observed_at",
    "availability_basis",
    "policy_version",
    "evidence",
    "line_number",
    "line_hash",
    "sha256",
    "source_key",
)
SCHEDULE_FIELDS = (
    "id",
    "match_id",
    "revision",
    "raw_id",
    "local_date",
    "source_timezone",
    "kickoff_utc",
    "time_precision",
    "status",
    "venue",
    "neutral",
    "event_at",
    "available_at",
    "observed_at",
    "availability_basis",
    "evidence",
    "line_number",
    "line_hash",
    "sha256",
    "source_key",
)


class PitQuery(Contract):
    target_match_id: UUID
    cutoff: datetime
    mode: Literal["HISTORICAL_REPLAY", "LIVE"] = "HISTORICAL_REPLAY"
    namespace: Namespace = Namespace.REAL
    policy_version: Literal["p1-v1", "p1-strict-v1"] = STRICT_POLICY
    competition_key: Key | None = None
    team_id: UUID | None = None
    last_n: int = Field(default=5, ge=1, le=50)

    @field_validator("cutoff")
    @classmethod
    def normalize_cutoff(cls, value: datetime) -> datetime:
        return utc(value)


def projected(row: RowMapping, fields: tuple[str, ...]) -> dict[str, Any]:
    return {key: row[key] for key in fields}


def select_visible(candidates: list[RowMapping], values: tuple[str, ...]) -> RowMapping | None:
    if not candidates:
        return None
    latest = candidates[0]
    if any(
        row["available_at"] == latest["available_at"]
        and any(row[key] != latest[key] for key in values)
        for row in candidates[1:]
    ):
        raise InputError("PIT_SIMULTANEOUS_CONFLICT")
    return latest


def select_revision(candidates: list[RowMapping], values: tuple[str, ...]) -> RowMapping | None:
    """Resolve admitted facts by their anchored revision, with ambiguity isolated."""
    if not candidates:
        return None
    groups: defaultdict[int, list[RowMapping]] = defaultdict(list)
    for candidate in candidates:
        groups[candidate["revision"]].append(candidate)
    current = None
    current_bound = None
    for revision in sorted(groups):
        entries = groups[revision]
        latest = select_visible(entries, values)
        assert latest is not None
        # A direct transition describes the value's own upper bound. A supplemental
        # publication only witnesses the anchored value, perhaps much later.
        direct = [e for e in entries if e["effective_upper_bound"] is not None]
        if direct:
            latest = select_visible(direct, values)
            assert latest is not None
            bound = latest["effective_upper_bound"]
        else:
            bound = min(e["available_at"] for e in entries)
        if (
            current is not None
            and current_bound is not None
            and any(current[key] != latest[key] for key in values)
        ):
            if direct and current["effective_upper_bound"] is None:
                # A direct correction supersedes an older archived witness.
                pass
            elif bound <= current_bound:
                raise InputError("PIT_UNRESOLVED_REVISION_ORDER")
        current, current_bound = latest, bound
    return current


def team_summary(results: list[dict[str, Any]], team: UUID, count: int) -> dict[str, Any]:
    chosen = [row for row in results if team in (row["home_id"], row["away_id"])][-count:]
    home = [row for row in chosen if row["home_id"] == team]
    away = [row for row in chosen if row["away_id"] == team]
    return {
        "team_id": team,
        "matches": len(chosen),
        "home_matches": len(home),
        "away_matches": len(away),
        "home_goals_for": sum(row["goals_home"] for row in home) if home else None,
        "home_goals_against": sum(row["goals_away"] for row in home) if home else None,
        "away_goals_for": sum(row["goals_away"] for row in away) if away else None,
        "away_goals_against": sum(row["goals_home"] for row in away) if away else None,
        "result_refs": [row["id"] for row in chosen],
    }


def inspect_pit(
    engine: Engine,
    query: PitQuery,
    *,
    evidence_gate: Callable[[RowMapping], bool] | None = None,
    receipt_hash: Callable[[RowMapping], str | None] | None = None,
) -> dict[str, Any]:
    params = {
        "ns": query.namespace,
        "target": query.target_match_id,
        "cutoff": query.cutoff,
        "live": query.mode == "LIVE",
        "league": query.competition_key,
        "team": query.team_id,
        "allow_conservative": query.mode == "HISTORICAL_REPLAY"
        and query.policy_version == POLICY_VERSION,
        "policy": query.policy_version,
    }
    extended_refs = (
        """
        ,he.id AS evidence_id,he.payload_sha256 AS evidence_sha256,he.payload AS evidence_payload,
        he.result_id AS anchored_result_id,he.schedule_id AS anchored_schedule_id,
        revoke.revision_id IS NOT NULL AS revoked,
        CASE WHEN he.id IS NULL AND v.availability_basis <> 'CONSERVATIVE_ASSUMPTION'
             THEN v.available_at END AS effective_upper_bound
    """
        if evidence_gate
        else ""
    )
    evidence_join = (
        """
        LEFT JOIN fra.historical_evidence he ON (he.namespace,he.id)=(v.namespace,v.id)
        LEFT JOIN fra.p2_evidence_revocations revoke
            ON (revoke.namespace,revoke.revision_id)=(v.namespace,v.id)
            AND (NOT :live OR revoke.created_at<=:cutoff)
    """
        if evidence_gate
        else ""
    )
    season_ref = ",sn.season_key" if evidence_gate else ""
    season_join = (
        "JOIN fra.seasons sn ON (sn.namespace,sn.id)=(m.namespace,m.season_id)"
        if evidence_gate
        else ""
    )
    neutral_ref = ",venues.neutral AS history_neutral" if evidence_gate else ""
    neutral_join = (
        """
        LEFT JOIN LATERAL (
            SELECT sr.neutral FROM fra.match_revisions sr
            WHERE (sr.namespace,sr.match_id,sr.raw_id)=(v.namespace,v.match_id,v.raw_id)
              AND sr.neutral IS NOT NULL AND sr.available_at<=:cutoff
              AND (NOT :live OR sr.observed_at<=:cutoff)
              AND sr.available_at<=v.available_at
            ORDER BY sr.available_at DESC,sr.revision DESC LIMIT 1
        ) venues ON v.availability_basis='FIRST_OBSERVED'
    """
        if evidence_gate
        else ""
    )
    resolver = select_revision if evidence_gate else select_visible
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
        target = one(
            conn,
            """
            SELECT m.id,m.home_id,m.away_id,m.competition_id,m.season_id,
                   c.competition_key,s.season_key
            FROM fra.matches m
            JOIN fra.competitions c ON (c.namespace,c.id)=(m.namespace,m.competition_id)
            JOIN fra.seasons s ON (s.namespace,s.id)=(m.namespace,m.season_id)
            WHERE m.namespace=:ns AND m.id=:target
        """,
            **params,
        )
        if target is None:
            raise InputError("PIT_UNKNOWN_TARGET")
        params["target_league"] = target["competition_id"]
        schedule_candidates = rows(
            conn,
            f"""
            SELECT v.*,{REFS}{extended_refs} FROM ({SCHEDULE_VERSIONS}) v
            {PROVENANCE} {evidence_join}
            WHERE v.namespace=:ns AND v.match_id=:target AND v.available_at<=:cutoff
              AND (NOT :live OR v.observed_at<=:cutoff)
            ORDER BY v.available_at DESC,v.id
        """,
            **params,
        )
        schedule = resolver(
            [r for r in schedule_candidates if evidence_gate is None or evidence_gate(r)],
            ("local_date", "source_timezone", "kickoff_utc", "status", "venue", "neutral"),
        )
        if schedule is None:
            raise InputError("PIT_UNKNOWN_TARGET_SCHEDULE")
        kickoff = schedule["kickoff_utc"]
        if kickoff is None and query.mode == "LIVE":
            raise InputError("PIT_UNKNOWN_KICKOFF")
        effective_boundary = kickoff or date_cutoff(
            schedule["local_date"], schedule["source_timezone"]
        )
        if query.cutoff > effective_boundary:
            raise InputError("PIT_AFTER_KICKOFF")
        if schedule["status"] != "SCHEDULED":
            raise InputError("PIT_UNUSABLE_TARGET_STATUS")

        candidates = rows(
            conn,
            f"""
            SELECT v.*,{REFS},m.home_id,m.away_id,m.competition_id
                   {extended_refs}{season_ref}{neutral_ref}
            FROM ({RESULT_VERSIONS}) v {PROVENANCE} {evidence_join}
            JOIN fra.matches m ON (m.namespace,m.id)=(v.namespace,v.match_id)
            JOIN fra.competitions c ON (c.namespace,c.id)=(m.namespace,m.competition_id)
            {season_join} {neutral_join}
            WHERE v.namespace=:ns AND v.match_id<>:target
              AND v.available_at<=:cutoff AND (NOT :live OR v.observed_at<=:cutoff)
              AND (
                (CAST(:league AS text) IS NULL AND m.competition_id=:target_league)
                OR c.competition_key=:league
              )
              AND (CAST(:team AS uuid) IS NULL OR :team IN (m.home_id,m.away_id))
              AND (v.availability_basis <> 'CONSERVATIVE_ASSUMPTION'
                   OR (:allow_conservative AND v.policy_version=:policy AND ({D2_NOT_EXCLUDED})))
            ORDER BY v.match_id,v.available_at DESC,v.id
        """,
            **params,
        )

    grouped: defaultdict[UUID, list[RowMapping]] = defaultdict(list)
    excluded: Counter[str] = Counter()
    for row in candidates:
        if evidence_gate is not None and not evidence_gate(row):
            excluded["unverified_publication"] += 1
            continue
        start = row["kickoff_utc"]
        if row["status"] == "FINISHED" and (
            (start is not None and start + timedelta(minutes=90) > row["available_at"])
            or (row["event_at"] is not None and row["event_at"] > row["available_at"])
            or (
                start is None
                and row["local_date"]
                >= query.cutoff.astimezone(ZoneInfo(row["source_timezone"])).date()
            )
        ):
            # Reject impossible timestamps before resolving revisions.
            excluded["future_or_unresolved_chronology"] += 1
            continue
        grouped[row["match_id"]].append(row)

    p2_fields = (
        (
            "evidence_id",
            "evidence_sha256",
            "effective_upper_bound",
            "anchored_result_id",
            "anchored_schedule_id",
        )
        if evidence_gate
        else ()
    )
    accepted: list[dict[str, Any]] = []
    for revisions in grouped.values():
        try:
            latest = resolver(
                revisions,
                (
                    "goals_home",
                    "goals_away",
                    "local_date",
                    "source_timezone",
                    "status",
                    "kickoff_utc",
                    "event_at",
                ),
            )
        except InputError as error:
            reason = (
                "unresolved_revision_order"
                if error.code == "PIT_UNRESOLVED_REVISION_ORDER"
                else "simultaneous_conflict"
            )
            excluded[reason] += 1
            continue
        assert latest is not None
        if latest["status"] != "FINISHED":
            excluded["non_regulation_result"] += 1
            continue
        projected_result = projected(
            latest, RESULT_FIELDS + p2_fields + (("history_neutral",) if evidence_gate else ())
        )
        if evidence_gate:
            projected_result.pop("evidence")
            projected_result["receipt_sha256"] = receipt_hash(latest) if receipt_hash else None
        accepted.append(projected_result)

    accepted.sort(
        key=lambda row: (
            row["kickoff_utc"] or date_cutoff(row["local_date"], row["source_timezone"]),
            str(row["match_id"]),
        )
    )
    projected_schedule = projected(schedule, SCHEDULE_FIELDS + p2_fields)
    if evidence_gate:
        for field in ("evidence", "venue", "anchored_result_id"):
            projected_schedule.pop(field)
        projected_schedule["receipt_sha256"] = receipt_hash(schedule) if receipt_hash else None
    snapshot = {
        "query": query.model_dump(mode="json"),
        "target": {
            **(
                {
                    k: v
                    for k, v in target.items()
                    if k not in {"competition_key", "season_key"} or evidence_gate
                }
            ),
            "schedule": projected_schedule,
            "virtual_date_cutoff": kickoff is None,
        },
        "results": accepted,
        "excluded_fields": EXCLUDED_FIELDS,
        "features": [
            team_summary(accepted, target[key], query.last_n) for key in ("home_id", "away_id")
        ],
    }
    return {
        **snapshot,
        "input_sha256": json_hash(snapshot),
        "visible_exclusion_counts": dict(sorted(excluded.items())),
    }


def read_input_refs(
    engine: Engine,
    namespace: Namespace,
    refs: tuple[UUID, ...],
) -> list[dict[str, Any]]:
    if len(refs) > 20_000 or len(refs) != len(set(refs)):
        raise InputError("PIT_INVALID_REFS")
    with engine.connect() as conn:
        found = rows(
            conn,
            f"""
            SELECT v.*,{REFS},m.home_id,m.away_id,m.competition_id
            FROM ({RESULT_VERSIONS}) v {PROVENANCE}
            JOIN fra.matches m ON (m.namespace,m.id)=(v.namespace,v.match_id)
            WHERE v.namespace=:ns AND v.id=ANY(CAST(:refs AS uuid[]))
        """,
            ns=namespace,
            refs=list(refs),
        )
    by_id = {row["id"]: row for row in found}
    if len(by_id) != len(refs):
        raise InputError("PIT_UNKNOWN_REF")
    return [projected(by_id[ref], RESULT_FIELDS) for ref in refs]
