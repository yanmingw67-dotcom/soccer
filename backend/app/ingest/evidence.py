"""Ingest reviewed evidence for existing P1 records without changing their revisions."""

from collections import Counter
from datetime import date, datetime, timedelta
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, Field, model_validator
from sqlalchemy import Connection, Engine, text
from sqlalchemy.engine import RowMapping

from backend.app.db.history import insert, one
from backend.app.ingest.contracts import (
    Contract,
    Hash,
    InputError,
    Key,
    Namespace,
    Text,
    check_uri,
    conservative_bound,
    date_cutoff,
    json_hash,
    utc,
)
from backend.app.ingest.review_scope import EVIDENCE_SCOPES
from backend.app.ingest.service import source_row

APPROVAL = "fra-p1-d-plus-2-conditional-2026-11-29"
Goal = Annotated[int, Field(ge=0, strict=True)]


class Claim(Contract):
    season: Key
    home: Key
    away: Key
    local_date: date
    kickoff_utc: AwareDatetime | None
    raw_sha256: Hash
    raw_line_sha256: Hash
    ref: Text
    review: Text


class ScoredClaim(Claim):
    score: tuple[Goal, Goal]


class ResultClaim(ScoredClaim):
    kind: Literal["D_PLUS_2"]
    normal_finish: Literal[True]
    date_verified: Literal[True]
    change_screen: Literal["CLEAR"]
    change_ref: Text
    approval: Literal["fra-p1-d-plus-2-conditional-2026-11-29"]
    policy_version: Literal["p1-v1"]


class PublishedClaim(Claim):
    available_at: AwareDatetime
    publication_ref: Text


class ScheduleClaim(PublishedClaim):
    kind: Literal["SCHEDULE"]
    # Version 1 packets may retain this archive corroboration in the audit store.
    score: tuple[Goal, Goal] | None = None


class StrictResultClaim(PublishedClaim, ScoredClaim):
    kind: Literal["STRICT_RESULT"]


class Exclusion(ScoredClaim):
    kind: Literal["EXCLUSION"]
    reason: Literal["RESCHEDULED", "DISPUTED", "REPLAY", "CORRECTED", "UNRESOLVED"]


EvidenceClaim = Annotated[
    ResultClaim | ScheduleClaim | StrictResultClaim | Exclusion, Field(union_mode="left_to_right")
]


class EvidencePacket(Contract):
    version: Literal[1] = 1
    namespace: Namespace = Namespace.REAL
    competition: Key
    source_key: Key
    terms_ref: Text
    reviewed_by: Text
    claims: list[EvidenceClaim] = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def validate_real(self) -> "EvidencePacket":
        if self.namespace == Namespace.REAL:
            scope = EVIDENCE_SCOPES.get((self.source_key, self.competition))
            if scope is None or any(
                claim.season not in scope.seasons
                or isinstance(claim, ResultClaim)
                and claim.season not in scope.d2_seasons
                for claim in self.claims
            ):
                raise ValueError("evidence outside the approved source, competition and season")
            check_uri(self.terms_ref)
            for claim in self.claims:
                check_uri(claim.ref)
                if isinstance(claim, ResultClaim):
                    check_uri(claim.change_ref)
                if isinstance(claim, PublishedClaim):
                    check_uri(claim.publication_ref)
        return self


BASE = """
    SELECT r.*,m.id AS fixture_id,raw.line_hash,a.sha256,
           s.id AS schedule_id,s.local_date AS schedule_date,s.kickoff_utc AS schedule_kickoff,
           s.status AS schedule_status
    FROM fra.matches m
    JOIN fra.competitions c ON (c.namespace,c.id)=(m.namespace,m.competition_id)
    JOIN fra.seasons sn ON (sn.namespace,sn.id)=(m.namespace,m.season_id)
    JOIN fra.teams h ON (h.namespace,h.id)=(m.namespace,m.home_id)
    JOIN fra.teams g ON (g.namespace,g.id)=(m.namespace,m.away_id)
    JOIN LATERAL (
        SELECT * FROM fra.match_results WHERE namespace=m.namespace AND match_id=m.id
        ORDER BY revision DESC LIMIT 1
    ) r ON true
    JOIN LATERAL (
        SELECT * FROM fra.match_revisions WHERE namespace=m.namespace AND match_id=m.id
        ORDER BY revision DESC LIMIT 1
    ) s ON true
    JOIN fra.raw_records raw ON (raw.namespace,raw.id)=(r.namespace,r.raw_id)
    JOIN fra.import_batches b ON (b.namespace,b.id)=(raw.namespace,raw.batch_id)
    JOIN fra.raw_artifacts a ON (a.namespace,a.id)=(b.namespace,b.artifact_id)
    WHERE m.namespace=:ns AND c.competition_key=:competition AND sn.season_key=:season
      AND h.team_key=:home AND g.team_key=:away
"""


def get_base(conn: Connection, packet: EvidencePacket, claim: EvidenceClaim) -> RowMapping:
    base = one(
        conn,
        BASE,
        ns=packet.namespace,
        competition=packet.competition,
        season=claim.season,
        home=claim.home,
        away=claim.away,
    )
    if base is None or base["status"] != "FINISHED":
        raise InputError("EVIDENCE_NO_REGULATION_RESULT")
    if (
        (claim.local_date, claim.kickoff_utc) != (base["local_date"], base["kickoff_utc"])
        or claim.score is not None
        and claim.score != (base["goals_home"], base["goals_away"])
        or (claim.raw_sha256, claim.raw_line_sha256) != (base["sha256"], base["line_hash"])
    ):
        raise InputError("EVIDENCE_BASE_MISMATCH")
    return base


def has_changes(conn: Connection, packet: EvidencePacket, base: RowMapping) -> bool:
    result = one(
        conn,
        """
        SELECT
            EXISTS (SELECT 1 FROM fra.match_results
                    WHERE namespace=:ns AND match_id=:id AND
                        (status<>'FINISHED' OR
                        (local_date,kickoff_utc,goals_home,goals_away)
                         IS DISTINCT FROM (:day,CAST(:kickoff AS timestamptz),:home,:away)))
         OR EXISTS (SELECT 1 FROM fra.match_revisions
                    WHERE namespace=:ns AND match_id=:id AND
                        (status NOT IN ('SCHEDULED','FINISHED') OR
                         (local_date,kickoff_utc) IS DISTINCT FROM
                             (:day,CAST(:kickoff AS timestamptz))))
         OR EXISTS (SELECT 1 FROM fra.historical_evidence
                    WHERE namespace=:ns AND match_id=:id AND kind='EXCLUSION') AS changed
    """,
        ns=packet.namespace,
        id=base["fixture_id"],
        day=base["local_date"],
        kickoff=base["kickoff_utc"],
        home=base["goals_home"],
        away=base["goals_away"],
    )
    assert result is not None
    return bool(result["changed"])


def valid_time(
    conn: Connection,
    packet: EvidencePacket,
    claim: EvidenceClaim,
    base: RowMapping,
    now: datetime,
) -> datetime | None:
    if isinstance(claim, Exclusion):
        return None
    kickoff = base["kickoff_utc"]
    boundary = kickoff or date_cutoff(base["local_date"], base["source_timezone"])
    if isinstance(claim, ResultClaim):
        if base["availability_basis"] != "UNKNOWN":
            raise InputError("EVIDENCE_RESULT_ALREADY_TIMED")
        if has_changes(conn, packet, base):
            raise InputError("EVIDENCE_MATCH_CHANGED")
        available = conservative_bound(base["local_date"], base["source_timezone"])
    else:
        available = utc(claim.available_at)

    if available > now:
        raise InputError("EVIDENCE_FUTURE_PUBLICATION")
    if claim.kind == "SCHEDULE":
        if (
            available > boundary
            or base["schedule_status"] != "FINISHED"
            or (base["schedule_date"], base["schedule_kickoff"]) != (base["local_date"], kickoff)
        ):
            raise InputError("EVIDENCE_INVALID_SCHEDULE")
    elif (
        (kickoff is not None and available < kickoff + timedelta(minutes=90))
        or (base["event_at"] is not None and available < base["event_at"])
        or (kickoff is None and available <= boundary)
    ):
        raise InputError("EVIDENCE_INVALID_RESULT_TIME")
    return available


def supplement(engine: Engine, packet: EvidencePacket) -> dict[str, Any]:
    counts: Counter[str] = Counter()
    rejected: Counter[str] = Counter()
    with engine.begin() as conn:
        scope = f"fra-p1-{packet.namespace}"
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:scope))"), {"scope": scope})
        clock = one(conn, "SELECT clock_timestamp() AS observed")
        assert clock is not None
        source = source_row(conn, packet.namespace, packet.source_key)
        allowed = "APPROVED" if packet.namespace == Namespace.REAL else "FIXTURE"
        if (
            not source["enabled"]
            or source["terms_status"] != allowed
            or source["terms_ref"] != packet.terms_ref
            or source["verified_at"] > clock["observed"]
        ):
            raise InputError("EVIDENCE_SOURCE_NOT_AUTHORIZED")
        # Exclusions take precedence regardless of manifest order.
        for claim in sorted(packet.claims, key=lambda item: item.kind != "EXCLUSION"):
            try:
                base = get_base(conn, packet, claim)
                payload = claim.model_dump(mode="json") | {
                    "source_key": packet.source_key,
                    "terms_ref": packet.terms_ref,
                    "reviewed_by": packet.reviewed_by,
                    "raw_availability_basis": base["availability_basis"],
                }
                if isinstance(claim, ScheduleClaim) and claim.score is None:
                    payload.pop("score")
                checksum = json_hash(payload)
                reused = one(
                    conn,
                    """
                    SELECT id FROM fra.historical_evidence
                    WHERE namespace=:ns AND match_id=:match AND payload_sha256=:sha
                """,
                    ns=packet.namespace,
                    match=base["fixture_id"],
                    sha=checksum,
                )
                if reused:
                    counts["reused"] += 1
                    continue
                available = valid_time(conn, packet, claim, base, clock["observed"])
                insert(
                    conn,
                    "historical_evidence",
                    {
                        "namespace": packet.namespace,
                        "match_id": base["fixture_id"],
                        "result_id": base["id"],
                        "schedule_id": base["schedule_id"] if claim.kind == "SCHEDULE" else None,
                        "source_id": source["id"],
                        "kind": claim.kind,
                        "available_at": available,
                        "payload": payload,
                        "payload_sha256": checksum,
                    },
                    json_fields=("payload",),
                )
                counts[claim.kind] += 1
            except InputError as exc:
                rejected[exc.code] += 1
    return {"namespace": packet.namespace, "counts": dict(counts), "rejected": dict(rejected)}
