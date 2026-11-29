from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError
from sqlalchemy import Engine, text
from sqlalchemy.exc import ProgrammingError
from test_p1_history import Scenario, fixture_row, score_row, stamp
from test_p1_history import importer_engine as importer_engine
from test_p1_history import owner_engine as owner_engine
from test_p2_research import CATALOG, CODE, worker_engine
from test_p2_research import p2_scenario as p2_scenario
from test_p2_research import worker as worker

from backend.app.config.settings import Settings
from backend.app.db.history import insert
from backend.app.features.pit import PitQuery
from backend.app.features.training import TrainingSnapshot, freeze_training
from backend.app.ingest.contracts import InputError, Namespace, json_hash
from backend.app.prediction.research import predict

TEST = Namespace.TEST


def proof(
    s: Scenario,
    owner: Engine,
    match: str,
    result: dict[str, Any],
    kind: str,
    at: str,
    schedule: dict[str, Any] | None = None,
) -> UUID:
    # Recreate a legacy evidence payload containing the final score and nested audit content.
    payload = {
        "score": [result["goals_home"], result["goals_away"]],
        "ref": "legacy",
        "nested": {"halftime": [2, 1], "shots": 32},
    }
    with owner.begin() as conn:
        identifier = insert(
            conn,
            "historical_evidence",
            {
                "namespace": TEST,
                "match_id": s.data(match)["id"],
                "result_id": result["id"],
                "schedule_id": schedule["id"] if schedule else None,
                "source_id": s.source_id,
                "kind": kind,
                "available_at": stamp(at),
                "payload": payload,
                "payload_sha256": json_hash(payload),
            },
            json_fields=("payload",),
        )
    assert identifier is not None
    return identifier


def test_r01_counterfactual_target_corrected_score_preserves_math(
    p2_scenario: Scenario,
    worker: Engine,
    owner_engine: Engine,
) -> None:
    s = p2_scenario
    initial = score_row(
        "target",
        "Alpha",
        "Beta",
        **{
            "Date": "2024-02-10",
            "Time": "19:00",
            "ScheduleAvailableAt": "",
            "ScheduleEvidence": "",
            "ResultAvailableAt": "",
            "ResultEvidence": "",
            "ResultEventAt": "",
        },
    )
    s.ingest(initial, score_row("history", "Alpha", "Gamma"))
    original = s.data("target")
    old = proof(
        s,
        owner_engine,
        "target",
        original["results"][-1],
        "SCHEDULE",
        "2024-01-10T00:00:00Z",
        original["schedule"][-1],
    )
    rule = PitQuery(
        target_match_id=original["id"], cutoff=stamp("2024-02-10T18:00:00Z"), namespace=TEST
    )
    before = freeze_training(s.engine, rule, s.manifest.competition_key, CATALOG)
    previous = predict(worker, before, "B0", CODE, 1)
    imported = s.ingest(
        initial
        | {"FTHG": "3", "FTAG": "2", "FTR": "H", "RevisionEvidence": "observed archive correction"},
        observed=stamp("2024-03-04T00:00:00Z"),
    )
    assert imported["counts"]["rejected"] == 0
    corrected = s.data("target")
    last_result = max(corrected["results"], key=lambda item: item["revision"])
    assert last_result["goals_home"] == 3
    with owner_engine.begin() as conn:
        conn.execute(
            text("""
            INSERT INTO fra.p2_evidence_revocations(namespace,revision_id,reason)
            VALUES ('TEST',:id,'counterfactual legacy audit')
        """),
            {"id": old},
        )
    proof(
        s,
        owner_engine,
        "target",
        last_result,
        "SCHEDULE",
        "2024-01-10T00:00:00Z",
        corrected["schedule"][-1],
    )
    after = freeze_training(s.engine, rule, s.manifest.competition_key, CATALOG)
    revised = predict(worker, after, "B0", CODE, 1)
    assert before.feature_sha256 == after.feature_sha256
    assert before.sha256 != after.sha256
    assert previous["probabilities"] == revised["probabilities"]
    safe = after.content
    assert "score" not in str(safe["features"]["target"])
    assert "score" not in str(safe["audit"]["schedule"])
    safe["features"]["target"]["schedule"]["metadata"] = {"post_match": {"score": [3, 2]}}
    with pytest.raises(ValidationError):
        TrainingSnapshot.from_wire(safe)


def test_r02_postgresql_denies_queries_for_predictor(api_settings: Settings) -> None:
    with worker_engine(api_settings, "model") as engine:
        for relation in (
            "match_results",
            "evaluations",
            "backtest_items",
            "backtest_results",
            "backtest_runs",
            "backtest_folds",
            "historical_evidence",
        ):
            with pytest.raises(ProgrammingError) as blocked, engine.connect() as conn:
                conn.execute(text(f"SELECT * FROM fra.{relation} LIMIT 1"))
            assert getattr(blocked.value.orig, "sqlstate", None) == "42501"

        # New snapshots can contain this target as a historical observation in other runs.
        with pytest.raises(ProgrammingError) as blocked, engine.connect() as conn:
            conn.execute(text("SELECT content FROM fra.feature_snapshots LIMIT 1"))
        assert getattr(blocked.value.orig, "sqlstate", None) == "42501"
        with engine.connect() as conn:
            conn.execute(text("SELECT id, namespace, sha256 FROM fra.feature_snapshots LIMIT 1"))


def test_r04_late_score_proof_cannot_override_confirmed_correction(
    p2_scenario: Scenario,
    owner_engine: Engine,
) -> None:
    s = p2_scenario
    original_row = score_row("history", "Alpha", "Gamma")
    s.ingest(fixture_row(), original_row)
    original = s.data("history")["results"][0]
    s.ingest(
        original_row
        | {
            "FTHG": "2",
            "FTR": "H",
            "ResultAvailableAt": "2024-02-09T16:00:00Z",
            "RevisionEvidence": "confirmed correction",
        }
    )
    proof(s, owner_engine, "history", original, "STRICT_RESULT", "2024-02-10T13:00:00Z")
    target = s.data("target")["id"]
    for cutoff, expected in (("2024-02-09T10:00:00Z", 0), ("2024-02-10T18:00:00Z", 2)):
        query = PitQuery(target_match_id=target, cutoff=stamp(cutoff), namespace=TEST)
        assert (
            freeze_training(s.engine, query, s.manifest.competition_key, CATALOG)
            .observations()[0]
            .goals_home
            == expected
        )


def test_r04_late_old_schedule_proof_cannot_override_published_reschedule(
    p2_scenario: Scenario,
    owner_engine: Engine,
) -> None:
    s = p2_scenario
    s.ingest(
        score_row(
            "target",
            "Alpha",
            "Beta",
            Date="2024-02-10",
            Time="19:00",
            ResultAvailableAt="",
            ResultEvidence="",
            ResultEventAt="",
        )
    )
    old = s.data("target")
    schedule = next(r for r in old["schedule"] if r["status"] == "SCHEDULED")
    s.ingest(
        fixture_row(
            Time="20:00",
            ScheduleAvailableAt="2024-02-08T15:00:00Z",
            RevisionEvidence="confirmed reschedule",
        )
    )
    proof(
        s, owner_engine, "target", old["results"][0], "SCHEDULE", "2024-02-09T20:00:00Z", schedule
    )
    target = old["id"]
    for cutoff, hour in (("2024-02-07T10:00:00Z", 19), ("2024-02-10T18:00:00Z", 20)):
        query = PitQuery(target_match_id=target, cutoff=stamp(cutoff), namespace=TEST)
        snapshot = freeze_training(s.engine, query, s.manifest.competition_key, CATALOG)
        kickoff = snapshot.envelope.features.target.schedule.kickoff_utc
        assert kickoff and kickoff.hour == hour
    live = query.model_copy(update={"mode": "LIVE"})
    with pytest.raises(InputError, match="PIT_UNKNOWN_TARGET_SCHEDULE"):
        freeze_training(s.engine, live, s.manifest.competition_key, CATALOG)


def test_r04_contradictory_visible_revision_order_is_quarantined(p2_scenario: Scenario) -> None:
    s = p2_scenario
    original = score_row("history", "Alpha", "Gamma")
    s.ingest(fixture_row(), original)
    outcome = s.ingest(
        original
        | {
            "FTHG": "3",
            "FTR": "H",
            "ResultAvailableAt": "2024-02-08T13:59:00Z",
            "RevisionEvidence": "conflicting effective chronology",
        }
    )
    assert outcome["counts"]["rejected"] == 0
    query = PitQuery(
        target_match_id=s.data("target")["id"],
        cutoff=stamp("2024-02-10T18:00:00Z"),
        namespace=TEST,
    )
    snapshot = freeze_training(s.engine, query, s.manifest.competition_key, CATALOG)
    assert not snapshot.observations()
    assert snapshot.envelope.audit.visible_exclusions == {"unresolved_revision_order": 1}
