"""The Agent receives approved, target-bound values with no arbitrary text or RAW IDs."""

from typing import Annotated, Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import AwareDatetime, Field

from backend.app.features.training import TrainingSnapshot
from backend.app.ingest.contracts import Contract, Key, Namespace

Node = Literal["FORM", "SQUAD", "TACTICS", "SYNTHESIS"]
EvidenceFactor = Literal[
    "FORM", "LINEUP", "INJURY", "TACTICS", "RANK", "NEWS", "XG", "MODEL", "MARKET",
]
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
    team: Literal["HOME", "AWAY", "MATCH"]
    player: UUID | None = None
    values: dict[Literal[
        "matches", "home_matches", "away_matches", "goals_for", "goals_against",
        "home_goals_for", "home_goals_against", "away_goals_for", "away_goals_against",
        "rest_days_upper_bound", "value", "opponent_points_per_game", "sample_age_days",
        "winner_count", "b0_home", "b0_draw", "b0_away", "b1_home", "b1_draw", "b1_away",
        "b2_home", "b2_draw", "b2_away", "market_options", "market_complete",
        "sp_home", "sp_draw", "sp_away",
    ], Value] = Field(min_length=1, max_length=16)
    classification: Literal["FACT", "INFERENCE"]


EvidenceList = Annotated[tuple[Evidence, ...], Field(max_length=34)]


class AgentInput(Contract):
    run_id: UUID
    match_id: UUID
    cutoff: AwareDatetime
    deadline: AwareDatetime
    namespace: Namespace
    evidence: EvidenceList
    competition: Key | None = None
    season: Key | None = None
    kickoff: AwareDatetime | None = None
    neutral: bool | None = None
    home_id: UUID | None = None
    away_id: UUID | None = None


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
        opponents = {row.away if row.home == team else row.home for row, _ in selected}
        all_matches = snapshot.envelope.features.observations
        opponent_points = []
        for opponent in opponents:
            own = [row for row in all_matches if opponent in {row.home, row.away}][-5:]
            if own:
                margins = [(r.goals_home - r.goals_away) * (1 if r.home == opponent else -1)
                           for r in own]
                opponent_points.append(sum(3 if x > 0 else 1 if x == 0 else 0 for x in margins)
                                       / len(own))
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
                "rest_days_upper_bound": rest_upper_bound(
                    selected[-1][0].age_days
                    + ((context.schedule.kickoff_utc - context.cutoff).total_seconds() / 86400
                       if context.schedule.kickoff_utc else 0)
                ),
                "sample_age_days": round(selected[-1][0].age_days, 2),
                **({"opponent_points_per_game": round(
                    sum(opponent_points) / len(opponent_points), 2
                )} if opponent_points else {}),
            },
            classification="FACT",
        ))
    return items
