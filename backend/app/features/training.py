"""Admit only temporally proven observations, then freeze the selected values and references."""

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Engine
from sqlalchemy.engine import RowMapping

from backend.app.features.pit import STRICT_POLICY, PitQuery, inspect_pit
from backend.app.features.prematch import (
    EvidenceReference,
    HistoricalObservation,
    PrematchContext,
    SafeFeatures,
    SafeSchedule,
    SnapshotAudit,
    SnapshotEnvelope,
)
from backend.app.ingest.contracts import InputError, Namespace, date_cutoff, json_hash
from backend.app.ingest.review_scope import P1_EPL
from backend.app.modeling.baselines import Observation

ARCHIVE = re.compile(r"https://github.com/openfootball/football\.json/blob/([0-9a-f]{40})/(.+)")
EPL_ARTICLES = {
    "https://www.premierleague.com/en/news/3537201",
    "https://www.premierleague.com/en/news/4040106",
}
EXPECTED_REPO = "openfootball/football.json"


@dataclass(frozen=True, slots=True)
class PublicationCatalog:
    receipts: dict[str, dict[str, Any]]

    @classmethod
    def load(cls, path: Path) -> "PublicationCatalog":
        receipts: dict[str, dict[str, Any]] = {}
        data = json.loads(path.read_bytes())
        for item in data:
            if item["status"] != "VERIFIED_BY_CODEX":
                continue
            minimal = {
                key: item[key]
                for key in ("id", "at", "repo", "public", "head", "ref", "type", "archive_url")
            }
            if (
                item["public"] is not True
                or item["type"] != "PushEvent"
                or item["repo"] != EXPECTED_REPO
                or item["ref"] != "refs/heads/master"
                or json_hash(minimal) != item["receipt_sha256"]
                or not re.fullmatch("[0-9a-f]{64}", item["event_line_sha256"])
                or item["head"] in receipts
            ):
                raise InputError("PIT_INVALID_PUBLICATION_CATALOG")
            receipts[item["head"]] = item
        return cls(receipts)

    def receipt(self, row: RowMapping | dict[str, Any]) -> dict[str, Any] | None:
        match = ARCHIVE.fullmatch(row["evidence"] or "")
        if match is None:
            return None
        receipt = self.receipts.get(match[1])
        if not receipt or datetime.fromisoformat(receipt["at"]) != row["available_at"]:
            return None
        if row["evidence_payload"] and (
            row["evidence_payload"].get("publication_ref") != receipt["archive_url"]
            or f"push event {receipt['id']}."
            not in row["evidence_payload"].get("review", "").lower()
        ):
            return None
        return receipt

    def allows(self, row: RowMapping, *, live: bool) -> bool:
        if row["revoked"]:
            return False
        if row["namespace"] != Namespace.REAL:
            return True
        if row["evidence_id"] and json_hash(row["evidence_payload"]) != row["evidence_sha256"]:
            return False
        basis = row["availability_basis"]
        if basis == "CONSERVATIVE_ASSUMPTION":
            return (
                row["source_key"] == P1_EPL.source_key
                and row["season_key"] in P1_EPL.d2_seasons
                and not live
            )
        if basis == "FIRST_OBSERVED":
            return live and bool(row["available_at"] == row["observed_at"])
        if basis != "PUBLISHED":
            return False
        if row["source_key"] == P1_EPL.source_key and row["evidence"] in EPL_ARTICLES:
            return bool(row["status"] == "SCHEDULED")
        if row["source_key"] in {P1_EPL.source_key, "openfootball-p2"}:
            return self.receipt(row) is not None
        return False


@dataclass(frozen=True, slots=True)
class TrainingSnapshot:
    envelope: SnapshotEnvelope

    @classmethod
    def from_wire(cls, payload: dict[str, Any]) -> "TrainingSnapshot":
        return cls(SnapshotEnvelope.model_validate(payload))

    @property
    def content(self) -> dict[str, Any]:
        return self.envelope.model_dump(mode="json")

    @property
    def sha256(self) -> str:
        return json_hash(self.content)

    @property
    def feature_sha256(self) -> str:
        return json_hash(self.envelope.features.model_dump(mode="json"))

    def observations(self) -> tuple[Observation, ...]:
        return tuple(
            Observation(
                str(row.home),
                str(row.away),
                row.goals_home,
                row.goals_away,
                row.age_days,
                row.neutral,
            )
            for row in self.envelope.features.observations
        )


def evidence_reference(row: dict[str, Any]) -> EvidenceReference:
    return EvidenceReference(
        version_id=row["id"],
        revision=row["revision"],
        raw_id=row["raw_id"],
        raw_sha256=row["sha256"],
        line_sha256=row["line_hash"],
        evidence_id=row["evidence_id"],
        evidence_sha256=row["evidence_sha256"],
        anchor_revision_id=row["anchored_schedule_id"]
        or row.get("anchored_result_id")
        or row["id"],
        available_at=row["available_at"],
        observed_at=row["observed_at"],
        effective_upper_bound=row["effective_upper_bound"],
        receipt_sha256=row["receipt_sha256"],
    )


def freeze_training(
    engine: Engine,
    query: PitQuery,
    competition: str,
    catalog: PublicationCatalog,
) -> TrainingSnapshot:
    if query.competition_key is not None or query.team_id is not None:
        raise InputError("MODEL_TRAINING_FORCE_SAME_COMPETITION")
    if query.policy_version != STRICT_POLICY and (
        competition != P1_EPL.competition or query.mode != "HISTORICAL_REPLAY"
    ):
        raise InputError("PIT_D2_NOT_APPROVED")

    def receipt_hash(row: RowMapping) -> str | None:
        receipt = catalog.receipt(row)
        return str(receipt["receipt_sha256"]) if receipt else None

    raw = inspect_pit(
        engine,
        query,
        evidence_gate=lambda row: catalog.allows(row, live=query.mode == "LIVE"),
        receipt_hash=receipt_hash,
    )
    target = raw["target"]
    if target["competition_key"] != competition:
        raise InputError("PIT_TARGET_COMPETITION_MISMATCH")
    if query.policy_version != STRICT_POLICY and target["season_key"] not in P1_EPL.d2_seasons:
        raise InputError("PIT_D2_NOT_APPROVED")
    schedule = target["schedule"]
    observations = []
    references = []
    for row in raw["results"]:
        when = row["kickoff_utc"] or date_cutoff(row["local_date"], row["source_timezone"])
        if when >= query.cutoff:
            raise InputError("PIT_FUTURE_TRAINING_MATCH")
        observations.append(
            HistoricalObservation(
                match_id=row["match_id"],
                home=row["home_id"],
                away=row["away_id"],
                local_date=row["local_date"],
                goals_home=row["goals_home"],
                goals_away=row["goals_away"],
                age_days=(query.cutoff - when).total_seconds() / 86400,
                neutral=row["history_neutral"],
            )
        )
        references.append(evidence_reference(row))
    context = PrematchContext(
        match_id=target["id"],
        home_id=target["home_id"],
        away_id=target["away_id"],
        competition=competition,
        season=target["season_key"],
        namespace=query.namespace,
        cutoff=query.cutoff,
        mode=query.mode,
        policy=query.policy_version,
        schedule=SafeSchedule(
            local_date=schedule["local_date"],
            kickoff_utc=schedule["kickoff_utc"],
            time_precision=schedule["time_precision"],
            neutral=schedule["neutral"],
            status=schedule["status"],
        ),
    )
    return TrainingSnapshot(
        SnapshotEnvelope(
            schema_version=2,
            missing={"xg": True, "lineups": True, "market": True},
            features=SafeFeatures(target=context, observations=tuple(observations)),
            audit=SnapshotAudit(
                schedule=evidence_reference(schedule),
                training_results=tuple(references),
                catalog_sha256=json_hash(catalog.receipts),
                visible_exclusions=raw["visible_exclusion_counts"],
            ),
        )
    )
