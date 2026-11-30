"""The Agent receives approved, target-bound values with no arbitrary text or RAW IDs."""

from typing import Annotated, Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import AwareDatetime, Field

from backend.app.features.training import TrainingSnapshot
from backend.app.ingest.contracts import Contract, Key, Namespace

Node = Literal["FORM", "SQUAD", "TACTICS", "SYNTHESIS"]
EvidenceFactor = Literal["FORM", "LINEUP", "INJURY", "TACTICS", "RANK", "NEWS", "XG"]
Value = int | float | Literal[
    "CONFIRMED_STARTER", "EXPECTED_STARTER", "CONFIRMED_ABSENT", "REPORTED_ABSENT",
    "UNKNOWN", "PRESSING", "LOW_BLOCK", "ROTATION", "QUALIFICATION_POSSIBLE",
]


class Evidence(Contract):
    id: UUID
    factor: EvidenceFactor
    source: Key
    observed_at: AwareDatetime
    available_at: AwareDatetime
    published_at: AwareDatetime | None = None
    event_at: AwareDatetime | None = None
    team: Literal["HOME", "AWAY"]
    player: UUID | None = None
    values: dict[Literal[
        "matches", "home_matches", "away_matches", "goals_for", "goals_against",
        "home_goals_for", "home_goals_against", "away_goals_for", "away_goals_against",
        "rest_days_upper_bound", "value",
    ], Value] = Field(min_length=1, max_length=10)
    classification: Literal["FACT", "INFERENCE"]


EvidenceList = Annotated[tuple[Evidence, ...], Field(max_length=34)]


class AgentInput(Contract):
    run_id: UUID
    match_id: UUID
    cutoff: AwareDatetime
    deadline: AwareDatetime
    namespace: Namespace
    evidence: EvidenceList


def rest_upper_bound(age: float) -> float:
    # Some legacy observations carry a local date only. The UTC age is not exact rest.
    return round(age + 1, 2)


def historical_form(snapshot: TrainingSnapshot) -> list[Evidence]:
    context = snapshot.envelope.features.target
    items = []
    for side, team in (("HOME", context.home_id), ("AWAY", context.away_id)):
        selected = [
            (row, ref) for row, ref in zip(
                snapshot.envelope.features.observations,
                snapshot.envelope.audit.training_results,
                strict=True,
            ) if team in (row.home, row.away)
        ][-5:]
        if not selected:
            continue
        home = [row for row, _ in selected if row.home == team]
        away = [row for row, _ in selected if row.away == team]
        hg, ha = sum(r.goals_home for r in home), sum(r.goals_away for r in home)
        ag, aa = sum(r.goals_away for r in away), sum(r.goals_home for r in away)
        items.append(Evidence(
            id=uuid5(NAMESPACE_URL, f"fra/p3/form/{snapshot.sha256}/{team}"),
            factor="FORM", source="p2-strict-history",
            observed_at=max(ref.observed_at for _, ref in selected),
            available_at=max(ref.available_at for _, ref in selected), team=side,
            values={
                "matches": len(selected), "home_matches": len(home), "away_matches": len(away),
                "goals_for": hg + ag, "goals_against": ha + aa,
                "home_goals_for": hg, "home_goals_against": ha,
                "away_goals_for": ag, "away_goals_against": aa,
                "rest_days_upper_bound": rest_upper_bound(selected[-1][0].age_days),
            },
            classification="FACT",
        ))
    return items
