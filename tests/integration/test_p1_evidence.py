from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import Engine, text
from test_p1_history import Scenario, fixture_row, score_row, stamp
from test_p1_history import importer_engine as importer_engine

from backend.app.features.pit import read_input_refs
from backend.app.ingest.contracts import POLICY_VERSION, InputError, Namespace, json_text
from backend.app.ingest.evidence import APPROVAL, EvidencePacket, supplement
from backend.app.ingest.evidence_read import coverage, inspect_evidence

CUTOFF = "2024-02-10T18:00:00Z"


def archived(provider: str, home: str, away: str) -> dict[str, str]:
    return score_row(
        provider,
        home,
        away,
        ScheduleAvailableAt="",
        ScheduleEvidence="",
        ResultAvailableAt="",
        ResultEvidence="",
        ResultEventAt="",
    )


def claim(s: Scenario, provider: str, **extra: Any) -> dict[str, Any]:
    match = s.data(provider)
    base = match["results"][-1]
    return {
        "season": match["season_key"],
        "home": match["home"].casefold(),
        "away": match["away"].casefold(),
        "local_date": base["local_date"],
        "kickoff_utc": base["kickoff_utc"],
        "score": [base["goals_home"], base["goals_away"]],
        "raw_sha256": base["sha256"],
        "raw_line_sha256": base["line_hash"],
        "ref": "urn:fixture:completed",
        "review": "Independently checked fixture chronology",
    } | extra


def d2(s: Scenario, provider: str) -> dict[str, Any]:
    return claim(
        s,
        provider,
        kind="D_PLUS_2",
        normal_finish=True,
        date_verified=True,
        change_screen="CLEAR",
        change_ref="urn:fixture:dated-change-screen",
        approval=APPROVAL,
        policy_version=POLICY_VERSION,
    )


def packet(s: Scenario, *items: dict[str, Any], **extra: Any) -> EvidencePacket:
    return EvidencePacket.model_validate(
        {
            "namespace": s.ns,
            "competition": s.manifest.competition_key,
            "source_key": s.manifest.source_key,
            "terms_ref": "urn:fra:test:license",
            "reviewed_by": "fixture evidence reviewer",
            "claims": list(items),
        }
        | extra
    )


def test_R01_R04_late_evidence_keeps_unknown_raw_frozen_refs_and_real_observation(
    importer_engine: Engine,
    tmp_path: Path,
) -> None:
    s = Scenario(importer_engine, tmp_path, "r1-frozen")
    s.ingest(fixture_row(), score_row("known", "Alpha", "Gamma"), archived("old", "Beta", "Gamma"))
    old = s.data("old")
    assert old["results"][0]["availability_basis"] == "UNKNOWN"
    assert old["results"][0]["available_at"] is None
    old_raw = s.store.get(old["results"][0]["sha256"])
    frozen = s.pit(CUTOFF, policy=POLICY_VERSION)
    frozen_result_refs = tuple(row["id"] for row in frozen["results"])
    old_path = tmp_path / "frozen-experiment.json"
    old_path.write_text(json_text({"snapshot": frozen, "prediction_ref": "synthetic-old"}))
    artifact_before = old_path.read_bytes()

    request = packet(s, d2(s, "old"))
    before = datetime.now(UTC)
    assert supplement(s.engine, request)["counts"] == {"D_PLUS_2": 1}
    assert supplement(s.engine, request)["counts"] == {"reused": 1}
    reviewed = inspect_evidence(s.engine, s.ns, old["id"])["evidence"]
    assert len(reviewed) == 1
    receipt = reviewed[0]
    assert before <= receipt["observed_at"] <= datetime.now(UTC)
    assert receipt["observed_at"] > old["results"][0]["observed_at"]
    assert receipt["available_at"] == stamp("2024-02-10T00:00:00Z")
    assert receipt["payload"]["raw_availability_basis"] == "UNKNOWN"
    assert receipt["payload"]["approval"] == APPROVAL
    assert receipt["payload"]["policy_version"] == POLICY_VERSION
    with s.engine.connect() as conn:
        assert not conn.execute(
            text("""
            SELECT has_column_privilege(
                current_user, 'fra.historical_evidence', 'observed_at', 'INSERT'
            )
        """)
        ).scalar_one()
    assert s.data("old") == old
    assert s.store.get(old["results"][0]["sha256"]) == old_raw
    assert old_path.read_bytes() == artifact_before
    assert read_input_refs(s.engine, s.ns, frozen_result_refs) == frozen["results"]
    assert len(s.pit(CUTOFF)["results"]) == 1
    replay = s.pit(CUTOFF, policy=POLICY_VERSION)
    assert {row["id"] for row in replay["results"]} == {*frozen_result_refs, receipt["id"]}
    assert (
        read_input_refs(s.engine, s.ns, tuple(row["id"] for row in replay["results"]))
        == (replay["results"])
    )
    assert replay["input_sha256"] != frozen["input_sha256"]
    assert len(s.pit("2024-02-09T23:59:59.999999Z", policy=POLICY_VERSION)["results"]) == 1


def test_R02_schedule_and_result_evidence_are_independent(
    importer_engine: Engine,
    tmp_path: Path,
) -> None:
    s = Scenario(importer_engine, tmp_path, "r1-independent")
    target = archived("target", "Alpha", "Beta") | {"Date": "2024-02-11", "Time": "20:00"}
    s.ingest(
        target,
        archived("input", "Gamma", "Delta"),
        archived("strict", "Epsilon", "Zeta"),
        fixture_row("schedule-only", "Alpha", "Delta"),
    )
    target_id = UUID(str(s.data("target")["id"]))
    assert supplement(s.engine, packet(s, d2(s, "input")))["counts"] == {"D_PLUS_2": 1}
    with pytest.raises(InputError, match="PIT_UNKNOWN_TARGET_SCHEDULE"):
        s.pit(CUTOFF, policy=POLICY_VERSION)
    stats = coverage(s.engine, Namespace.TEST, s.manifest.competition_key)["seasons"]["2023-24"]
    assert stats["historical_targets"] == 1 and stats["d_plus_2_result"] == 1
    timed = claim(
        s,
        "target",
        kind="SCHEDULE",
        available_at=stamp("2024-02-07T00:00:00Z"),
        publication_ref="urn:fixture:dated-release",
    )
    published = claim(
        s,
        "strict",
        kind="STRICT_RESULT",
        available_at=stamp("2024-02-09T00:00:00Z"),
        publication_ref="urn:fixture:timestamped-score",
    )
    result = supplement(s.engine, packet(s, timed, published))
    assert result["counts"] == {"SCHEDULE": 1, "STRICT_RESULT": 1}
    assert s.pit(CUTOFF)["target"]["id"] == target_id
    assert len(s.pit(CUTOFF)["results"]) == 1
    assert len(s.pit(CUTOFF, policy=POLICY_VERSION)["results"]) == 2
    with pytest.raises(InputError, match="PIT_UNKNOWN_TARGET_SCHEDULE"):
        s.pit(CUTOFF, mode="LIVE")
    stats = coverage(s.engine, Namespace.TEST, s.manifest.competition_key)["seasons"]["2023-24"]
    assert (
        stats["historical_targets"],
        stats["normal_finish"],
        stats["strict_result"],
        stats["d_plus_2_result"],
    ) == (2, 3, 1, 1)


@pytest.mark.parametrize("reason", ["RESCHEDULED", "DISPUTED", "REPLAY", "CORRECTED", "UNRESOLVED"])
def test_R04_exclusions_take_precedence_and_preserve_old_refs(
    importer_engine: Engine,
    tmp_path: Path,
    reason: str,
) -> None:
    s = Scenario(importer_engine, tmp_path, f"r1-ex-{reason.lower()}")
    s.ingest(
        fixture_row(), archived("first", "Alpha", "Gamma"), archived("second", "Beta", "Delta")
    )
    first = d2(s, "first")
    assert supplement(s.engine, packet(s, first))["counts"] == {"D_PLUS_2": 1}
    frozen = s.pit(CUTOFF, policy=POLICY_VERSION)
    assert len(frozen["results"]) == 1
    result = supplement(
        s.engine,
        packet(
            s,
            d2(s, "second"),
            claim(s, "first", kind="EXCLUSION", reason=reason),
            claim(s, "second", kind="EXCLUSION", reason=reason),
        ),
    )
    assert result["counts"] == {"EXCLUSION": 2}
    assert result["rejected"] == {"EVIDENCE_MATCH_CHANGED": 1}
    assert s.pit(CUTOFF, policy=POLICY_VERSION)["results"] == []
    assert read_input_refs(s.engine, s.ns, (frozen["results"][0]["id"],)) == frozen["results"]


def test_R04_reject_invalid_time_unapproved_source_and_score_correction(
    importer_engine: Engine,
    tmp_path: Path,
) -> None:
    s = Scenario(importer_engine, tmp_path, "r1-invalid")
    base = archived("a", "Alpha", "Beta")
    s.ingest(base, archived("b", "Gamma", "Delta"))
    with pytest.raises(InputError, match="EVIDENCE_SOURCE_NOT_AUTHORIZED"):
        supplement(s.engine, packet(s, d2(s, "a"), terms_ref="urn:bad:license"))
    with pytest.raises(ValueError, match="normal_finish"):
        packet(s, d2(s, "a") | {"normal_finish": False})
    bad_score = d2(s, "a") | {"score": [4, 0]}
    bad_hash = d2(s, "a") | {"raw_line_sha256": "0" * 64}
    late = claim(
        s,
        "a",
        kind="SCHEDULE",
        available_at=stamp("2024-02-09T00:00:00Z"),
        publication_ref="urn:fixture:late-schedule",
    )
    invalid = supplement(s.engine, packet(s, bad_score, bad_hash, late))
    assert invalid["counts"] == {}
    assert invalid["rejected"] == {"EVIDENCE_BASE_MISMATCH": 2, "EVIDENCE_INVALID_SCHEDULE": 1}

    # Fix a changed score using P1's existing correction flow. The latest result is timed
    # by first observation; supplement may not attach an earlier conservative timestamp.
    corrected = base | {"FTHG": "1", "FTR": "H", "RevisionEvidence": "real fixture correction"}
    s.ingest(corrected)
    conflict = supplement(s.engine, packet(s, d2(s, "a")))
    assert conflict["rejected"] == {"EVIDENCE_RESULT_ALREADY_TIMED": 1}
    assert s.data("a")["results"][0]["goals_home"] == 0
    assert s.data("a")["results"][1]["goals_home"] == 1


def test_R04_subsequent_correction_retracts_d2_only_from_fresh_selection(
    importer_engine: Engine,
    tmp_path: Path,
) -> None:
    s = Scenario(importer_engine, tmp_path, "r1-later-correction")
    original = archived("old", "Beta", "Gamma")
    s.ingest(fixture_row(), original)
    assert supplement(s.engine, packet(s, d2(s, "old")))["counts"] == {"D_PLUS_2": 1}
    frozen = s.pit(CUTOFF, policy=POLICY_VERSION)
    assert len(frozen["results"]) == 1
    corrected = original | {"FTHG": "1", "FTR": "H", "RevisionEvidence": "fixture correction"}
    s.ingest(corrected)
    assert s.pit(CUTOFF, policy=POLICY_VERSION)["results"] == []
    assert read_input_refs(s.engine, s.ns, (frozen["results"][0]["id"],)) == frozen["results"]
