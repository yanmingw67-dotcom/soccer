"""Typed boundary used by prediction workers and future pre-match tool consumers."""

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from backend.app.ingest.contracts import Contract, Hash, Key, Namespace

Goals = Annotated[int, Field(strict=True, ge=0)]
Age = Annotated[float, Field(gt=0, allow_inf_nan=False)]


class SafeSchedule(Contract):
    local_date: date
    kickoff_utc: AwareDatetime | None
    time_precision: Literal["DATE", "MINUTE"]
    neutral: Annotated[bool, Field(strict=True)] | None
    status: Literal["SCHEDULED"]


class PrematchContext(Contract):
    match_id: UUID
    home_id: UUID
    away_id: UUID
    competition: Key
    season: Key
    namespace: Namespace
    cutoff: AwareDatetime
    mode: Literal["HISTORICAL_REPLAY", "LIVE"]
    policy: Literal["p1-strict-v1", "p1-v1"]
    schedule: SafeSchedule


class HistoricalObservation(Contract):
    match_id: UUID
    home: UUID
    away: UUID
    local_date: date
    goals_home: Goals
    goals_away: Goals
    age_days: Age
    neutral: Annotated[bool, Field(strict=True)] | None


class SafeFeatures(Contract):
    target: PrematchContext
    observations: tuple[HistoricalObservation, ...]

    @model_validator(mode="after")
    def prohibit_target_labels(self) -> "SafeFeatures":
        ids = {row.match_id for row in self.observations}
        if self.target.match_id in ids or len(ids) != len(self.observations):
            raise ValueError("invalid historical match references")
        return self


class EvidenceReference(Contract):
    version_id: UUID
    revision: Annotated[int, Field(strict=True, gt=0)]
    raw_id: UUID
    raw_sha256: Hash
    line_sha256: Hash
    evidence_id: UUID | None
    evidence_sha256: Hash | None
    anchor_revision_id: UUID
    available_at: AwareDatetime
    observed_at: AwareDatetime
    effective_upper_bound: AwareDatetime | None
    receipt_sha256: Hash | None


class SnapshotAudit(Contract):
    schedule: EvidenceReference
    training_results: tuple[EvidenceReference, ...]
    catalog_sha256: Hash
    visible_exclusions: dict[
        Literal[
            "unverified_publication",
            "future_or_unresolved_chronology",
            "simultaneous_conflict",
            "non_regulation_result",
            "unresolved_revision_order",
        ],
        int,
    ]


class MissingFeatures(Contract):
    xg: Literal[True]
    lineups: Literal[True]
    market: Literal[True]


class SnapshotEnvelope(Contract):
    schema_version: Literal[2]
    features: SafeFeatures
    missing: MissingFeatures
    audit: SnapshotAudit
