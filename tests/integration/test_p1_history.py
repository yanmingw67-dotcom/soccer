import csv
import io
import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from backend.app.config.settings import Settings
from backend.app.db.connection import build_engine
from backend.app.db.history import insert, rows
from backend.app.db.history_read import inspect_match, listing
from backend.app.features.pit import PitQuery, inspect_pit, read_input_refs
from backend.app.ingest import service
from backend.app.ingest.contracts import Alias, InputError, Manifest, Namespace, Source, json_hash
from backend.app.ingest.csv_adapter import CsvAdapter
from backend.app.ingest.service import import_csv, register_source
from backend.app.ingest.storage import RawStore
from backend.app.main import create_app

COLS = (
    "Div",
    "Date",
    "Time",
    "HomeTeam",
    "AwayTeam",
    "FTHG",
    "FTAG",
    "FTR",
    "Status",
    "MatchID",
    "ScheduleAvailableAt",
    "ScheduleEvidence",
    "ResultAvailableAt",
    "ResultEvidence",
    "ResultEventAt",
    "RevisionEvidence",
    "Extra",
)
DAY = "2024-02-10"
OBSERVED = datetime(2024, 3, 1, tzinfo=UTC)
NS = Namespace.TEST


def stamp(raw: str) -> datetime:
    return datetime.fromisoformat(raw.replace("Z", "+00:00"))


def fixture_row(
    provider: str = "target",
    home: str = "Alpha",
    away: str = "Beta",
    **changes: str,
) -> dict[str, str]:
    return {
        "Div": "T",
        "Date": DAY,
        "Time": "19:00",
        "HomeTeam": home,
        "AwayTeam": away,
        "Status": "SCHEDULED",
        "MatchID": provider,
        "ScheduleAvailableAt": "2024-01-01T00:00:00Z",
        "ScheduleEvidence": "fixture publication",
    } | changes


def score_row(provider: str, home: str, away: str, **changes: str) -> dict[str, str]:
    defaults = {
        "Date": "2024-02-08",
        "Time": "12:00",
        "Status": "FINISHED",
        "FTHG": "0",
        "FTAG": "0",
        "FTR": "D",
        "ResultAvailableAt": "2024-02-08T14:00:00Z",
        "ResultEvidence": "fixture final whistle",
        "ResultEventAt": "2024-02-08T13:55:00Z",
    }
    return fixture_row(provider, home, away, **(defaults | changes))


def csv_bytes(*entries: dict[str, str]) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, COLS)
    writer.writeheader()
    writer.writerows(entries)
    return stream.getvalue().encode()


def alias(name: str, canonical: str | None = None, end: date = date(2025, 8, 1)) -> Alias:
    return Alias(
        alias=name,
        team_key=canonical or name.casefold(),
        name=canonical or name,
        valid_from=date(2023, 8, 1),
        valid_to=end,
        reviewed_by="fixture-review",
        evidence="independent synthetic canonical registry",
    )


def mk_source(key: str, namespace: Namespace = NS) -> Source:
    return Source(
        source_key=key,
        namespace=namespace,
        name=key,
        terms_status="FIXTURE" if namespace != Namespace.REAL else "UNKNOWN",
        terms_ref="urn:fra:test:license",
        verified_at=stamp("2024-01-01T00:00:00Z"),
        allowed_use="automated fixture",
        coverage="isolated test",
    )


class Scenario:
    def __init__(
        self,
        engine: Engine,
        root: Path,
        key: str,
        namespace: Namespace = NS,
    ) -> None:
        self.engine = engine
        self.store = RawStore(root / namespace.lower())
        self.ns = namespace
        self.source_id = register_source(engine, mk_source(key, namespace))
        self.manifest = Manifest(
            adapter="mapped-csv",
            mapping_version="v1",
            source_key=key,
            dataset_kind=namespace,
            competition_key=key,
            country="Fixture",
            season_key="2023-24",
            starts_on=date(2023, 8, 1),
            ends_on=date(2024, 8, 1),
            expected_matches=30,
            provider_competition="T",
            provider_season="23",
            source_timezone="Europe/London",
            date_format="%Y-%m-%d",
            time_precision="MIXED",
            status_semantics="EXPLICIT",
            identity="PROVIDER_ID",
            identity_evidence="synthetic source IDs",
            authorization_ref="urn:fra:test:license",
            uri=f"urn:fra:test:{key}",
            filename="fixture.csv",
            aliases=[alias(x) for x in ("Alpha", "Beta", "Gamma", "Delta", "Epsilon", "Zeta")],
        )

    def ingest(
        self,
        *entries: dict[str, str],
        manifest: Manifest | None = None,
        observed: datetime = OBSERVED,
    ) -> dict[str, Any]:
        return import_csv(
            self.engine,
            self.store,
            manifest or self.manifest,
            csv_bytes(*entries),
            observed,
        )

    def data(self, provider_id: str) -> dict[str, Any]:
        with self.engine.connect() as conn:
            matches = rows(
                conn,
                """
                SELECT match_id FROM fra.match_source_links WHERE namespace=:ns AND source_id=:src
                  AND split_part(source_match_key,':',2)=:key
            """,
                ns=self.ns,
                src=self.source_id,
                key=provider_id,
            )
        assert len(matches) == 1
        return inspect_match(self.engine, matches[0]["match_id"], self.ns)

    def pit(
        self,
        cutoff: str,
        *,
        mode: str = "HISTORICAL_REPLAY",
        policy: str = "p1-strict-v1",
        target: str = "target",
        league: str | None = None,
    ) -> dict[str, Any]:
        query = PitQuery.model_validate(
            {
                "target_match_id": self.data(target)["id"],
                "cutoff": cutoff,
                "mode": mode,
                "namespace": self.ns,
                "policy_version": policy,
                "competition_key": league,
            }
        )
        return inspect_pit(self.engine, query)


@pytest.fixture
def importer_engine(api_settings: Settings) -> Iterator[Engine]:
    settings = api_settings.model_copy(
        update={
            "db_user": "fra_import",
            "db_password": SecretStr(os.environ["FRA_IMPORT_PASSWORD"]),
        }
    )
    engine = build_engine(settings)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def owner_engine(migration_settings: Settings) -> Iterator[Engine]:
    engine = build_engine(migration_settings)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def scenario(importer_engine: Engine, tmp_path: Path, request: pytest.FixtureRequest) -> Scenario:
    key = request.node.name.split("_")[1].lower()
    return Scenario(importer_engine, tmp_path, f"p1-{key}")


def test_D02_idempotent_consecutive_and_concurrent(scenario: Scenario) -> None:
    content = score_row("a", "Alpha", "Gamma")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: scenario.ingest(content), range(2)))
    assert sorted(result["reused"] for result in results) == [False, True]
    match = scenario.data("a")
    retained = scenario.ingest(content, observed=OBSERVED + timedelta(hours=1))
    assert retained["reused"] and retained["batch_id"] == results[0]["batch_id"]
    assert retained["snapshot_sha256"] == results[0]["snapshot_sha256"]
    assert scenario.data("a") == match
    assert len(match["results"]) == 1
    with scenario.engine.connect() as conn:
        assert (
            len(
                rows(
                    conn,
                    "SELECT id FROM fra.raw_artifacts WHERE source_id=:id",
                    id=scenario.source_id,
                )
            )
            == 2
        )


def test_D03_raw_duplicates_and_equivalent_files(scenario: Scenario) -> None:
    a = score_row("a", "Alpha", "Gamma")
    report = scenario.ingest(a, a)
    assert report["counts"]["created"] == 1 and report["counts"]["duplicate"] == 1
    snapshot = scenario.data("a")
    second = scenario.ingest(a | {"Extra": "new raw evidence"})
    assert second["counts"]["existing"] == 1
    assert second["raw_sha256"] != report["raw_sha256"]
    assert scenario.data("a") == snapshot
    with scenario.engine.connect() as conn:
        outcomes = rows(
            conn,
            """
            SELECT count(*) FROM fra.row_outcomes WHERE match_id=:id
        """,
            id=snapshot["id"],
        )
    assert outcomes[0]["count"] == 3


def test_D04_ambiguous_and_reviewed_aliases(scenario: Scenario) -> None:
    manifest = scenario.manifest.model_copy(
        update={
            "aliases": [*scenario.manifest.aliases, alias("Alpha", "other-alpha")],
        }
    )
    report = scenario.ingest(
        score_row("a", "Alpha", "Beta"),
        score_row("b", "Gammma", "Delta"),
        manifest=manifest,
    )
    assert report["issues"] == {"AMBIGUOUS_ALIAS": 1, "UNMAPPED_ALIAS": 1}
    assert report["standard_matches"] == 0
    approved = manifest.model_copy(
        update={
            "aliases": [
                *manifest.aliases,
                Alias(
                    alias="Gammma",
                    team_key="gamma",
                    name="Gamma",
                    valid_from=date(2023, 8, 1),
                    valid_to=date(2024, 8, 1),
                    reviewed_by="fixture-review",
                    evidence="source alias approved as a distinct reviewed mapping",
                ),
            ],
            "mapping_version": "v2",
        }
    )
    accepted = scenario.ingest(score_row("b", "Gammma", "Delta"), manifest=approved)
    assert accepted["counts"]["created"] == 1
    gamma = scenario.data("b")["home_id"]
    promoted = approved.model_copy(
        update={
            "season_key": "2024-25",
            "provider_season": "24",
            "starts_on": date(2024, 8, 1),
            "ends_on": date(2025, 8, 1),
        }
    )
    scenario.ingest(
        score_row(
            "promotion",
            "Gamma",
            "Delta",
            Date="2025-02-08",
            ResultAvailableAt="",
            ResultEventAt="",
            ResultEvidence="",
        ),
        manifest=promoted,
        observed=datetime(2025, 3, 1, tzinfo=UTC),
    )
    assert scenario.data("promotion")["home_id"] == gamma


def test_D05_reschedule_keeps_id_and_unknown_replay_is_quarantined(scenario: Scenario) -> None:
    original = fixture_row()
    scenario.ingest(original)
    match_id = scenario.data("target")["id"]
    moved = original | {
        "Date": "2024-02-17",
        "ScheduleAvailableAt": "2024-02-04T00:00:00Z",
        "RevisionEvidence": "official fixture move",
    }
    assert scenario.ingest(moved)["counts"]["revised"] == 1
    assert scenario.data("target")["id"] == match_id
    prior = scenario.pit("2024-02-03T00:00:00Z")
    after = scenario.pit("2024-02-04T00:00:00Z")
    assert prior["target"]["schedule"]["local_date"] == date(2024, 2, 10)
    assert after["target"]["schedule"]["local_date"] == date(2024, 2, 17)
    rescheduled_without_proof = original | {"Date": "2024-02-18", "ScheduleAvailableAt": ""}
    assert scenario.ingest(rescheduled_without_proof)["issues"] == {"UNVERIFIED_REVISION": 1}
    replay = moved | {"MatchID": "another", "Date": "2024-02-19"}
    assert scenario.ingest(replay)["issues"] == {"MATCH_IDENTITY_NOT_PROVEN": 1}


def test_D06_invalid_rows_and_file_errors_leave_no_half_results(scenario: Scenario) -> None:
    a = score_row("a", "Alpha", "Beta")
    report = scenario.ingest(
        a | {"HomeTeam": ""},
        a | {"FTHG": ""},
        a | {"FTHG": "-1"},
        a | {"FTHG": "0.5"},
        a | {"FTR": "H"},
        a | {"Date": "2024-02-30"},
        fixture_row() | {"Status": "bogus"},
    )
    assert report["counts"]["rejected"] == 7
    assert report["standard_matches"] == 0
    assert report["issues"]["INVALID_SCORE"] == 2
    for content, error in [
        (b"Div,Div\nT,T\n", "CSV_HEADER"),
        (b"Div,Date\n\x81\n", "CSV_ENCODING"),
        (csv_bytes(), "CSV_EMPTY"),
    ]:
        with pytest.raises(InputError, match=error):
            import_csv(scenario.engine, scenario.store, scenario.manifest, content, OBSERVED)


def test_D07_non_regulation_statuses_and_zero_zero(scenario: Scenario) -> None:
    scenario.ingest(
        fixture_row(),
        score_row("cancel", "Alpha", "Gamma", Status="CANCELLED"),
        score_row("postpone", "Alpha", "Delta", Status="POSTPONED"),
        score_row("abandon", "Gamma", "Delta", Status="ABANDONED"),
        score_row("award", "Beta", "Delta", Status="AWARDED"),
        score_row("unknown", "Alpha", "Zeta", Status="UNKNOWN"),
        score_row("normal", "Beta", "Gamma"),
    )
    pit = scenario.pit("2024-02-10T00:00:00Z")
    assert [(row["goals_home"], row["goals_away"]) for row in pit["results"]] == [(0, 0)]
    for key in ("cancel", "abandon", "award", "unknown"):
        assert scenario.data(key)["results"][0]["goals_home"] is None
    assert scenario.data("postpone")["results"] == []


def test_D09_safe_failures_abort_and_resume(
    scenario: Scenario,
    owner_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a = score_row("a", "Alpha", "Gamma")
    with owner_engine.begin() as conn:
        conn.execute(
            text("""
            CREATE FUNCTION fra.test_reject_insert() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'fixture storage failure'; END;
            $$
        """)
        )
        conn.execute(
            text("""
            CREATE TRIGGER fixture_fail BEFORE INSERT ON fra.quality_reports
            FOR EACH ROW EXECUTE FUNCTION fra.test_reject_insert()
        """)
        )
    try:
        with pytest.raises(InputError, match="IMPORT_IO_OR_DATABASE"):
            scenario.ingest(a)
    finally:
        with owner_engine.begin() as conn:
            conn.execute(text("DROP TRIGGER fixture_fail ON fra.quality_reports"))
            conn.execute(text("DROP FUNCTION fra.test_reject_insert()"))
    with scenario.engine.connect() as conn:
        failed = rows(
            conn,
            """
            SELECT b.id,b.state FROM fra.import_batches b
            JOIN fra.raw_artifacts a ON a.id=b.artifact_id
            WHERE a.source_id=:source
        """,
            source=scenario.source_id,
        )
        assert len(failed) == 1 and failed[0]["state"] == "FAILED"
        assert not rows(conn, "SELECT id FROM fra.raw_records WHERE batch_id=:b", b=failed[0]["id"])
    assert UUID(str(scenario.ingest(a)["batch_id"])) == failed[0]["id"]
    b = score_row("b", "Beta", "Gamma")
    with monkeypatch.context() as scope:

        def interrupt(*args: Any, **kwargs: Any) -> Any:
            raise KeyboardInterrupt

        scope.setattr(service, "summarize", interrupt)
        with pytest.raises(KeyboardInterrupt):
            scenario.ingest(b)
    assert scenario.ingest(b)["counts"]["created"] == 1


def test_D10_constraints_and_immutable_evidence(scenario: Scenario, owner_engine: Engine) -> None:
    scenario.ingest(score_row("a", "Alpha", "Beta"))
    match = scenario.data("a")
    with scenario.engine.connect() as conn:
        current = rows(conn, "SELECT * FROM fra.matches WHERE id=:id", id=match["id"])[0]
        link = rows(
            conn, "SELECT * FROM fra.match_source_links WHERE match_id=:id", id=match["id"]
        )[0]
        result = rows(conn, "SELECT * FROM fra.match_results WHERE match_id=:id", id=match["id"])[0]
    checks = [
        ("matches", dict(current) | {"id": uuid4(), "namespace": Namespace.SIMULATED}),
        ("matches", dict(current) | {"id": uuid4(), "away_id": current["home_id"]}),
        ("match_source_links", dict(link) | {"id": uuid4()}),
        ("match_results", dict(result) | {"id": uuid4(), "revision": 100, "goals_home": -1}),
        ("match_results", dict(result) | {"id": uuid4(), "revision": 100, "raw_id": uuid4()}),
    ]
    for table, values in checks:
        with pytest.raises(SQLAlchemyError), scenario.engine.begin() as conn:
            insert(conn, table, values)
    with pytest.raises(SQLAlchemyError), scenario.engine.begin() as conn:
        conn.execute(text("DELETE FROM fra.match_results WHERE id=:id"), {"id": result["id"]})
    for table, key in [("match_results", result["id"]), ("raw_records", result["raw_id"])]:
        with pytest.raises(SQLAlchemyError), owner_engine.begin() as conn:
            conn.execute(text(f"UPDATE fra.{table} SET id=id WHERE id=:id"), {"id": key})


def test_PIT01_exact_boundary_and_late_publication(scenario: Scenario) -> None:
    scenario.ingest(
        fixture_row(),
        score_row("equal", "Alpha", "Gamma", ResultAvailableAt="2024-02-09T14:00:00Z"),
        score_row("late", "Alpha", "Delta", ResultAvailableAt="2024-02-09T14:00:00.000001Z"),
    )
    past = scenario.pit("2024-02-09T14:00:00Z")
    assert [r["match_id"] for r in past["results"]] == [scenario.data("equal")["id"]]
    assert len(scenario.pit("2024-02-09T14:00:00.000001Z")["results"]) == 2
    assert scenario.pit("2024-02-09T22:00:00+08:00")["input_sha256"] == past["input_sha256"]


def test_PIT02_target_labels_and_observations_never_enter(scenario: Scenario) -> None:
    scenario.ingest(
        fixture_row(),
        score_row("historical", "Alpha", "Gamma"),
    )
    baseline = scenario.pit("2024-02-10T18:00:00Z")
    target = scenario.data("target")
    raw_id = target["schedule"][0]["raw_id"]
    at = stamp("2024-02-01T00:00:00Z")
    with scenario.engine.begin() as conn:
        insert(
            conn,
            "match_results",
            {
                "namespace": NS,
                "match_id": target["id"],
                "raw_id": raw_id,
                "revision": 1,
                "local_date": date(2024, 2, 1),
                "source_timezone": "Europe/London",
                "goals_home": 99,
                "goals_away": 99,
                "status": "FINISHED",
                "event_at": at,
                "available_at": at,
                "observed_at": at,
                "availability_basis": "PUBLISHED",
                "evidence": "intentionally forged synthetic fixture timestamp",
            },
        )
        for name in ("post_match_xg", "closing_odds", "lineup"):
            insert(
                conn,
                "match_observations",
                {
                    "namespace": NS,
                    "match_id": target["id"],
                    "raw_id": raw_id,
                    "revision": 1,
                    "feature_name": name,
                    "value": 99,
                    "unit": "fixture",
                    "quality": "TEST",
                    "event_at": at,
                    "available_at": at,
                    "observed_at": at,
                },
                json_fields=("value",),
            )
    assert scenario.pit("2024-02-10T18:00:00Z")["input_sha256"] == baseline["input_sha256"]


def test_PIT03_same_day_date_precision_and_future_events(scenario: Scenario) -> None:
    scenario.ingest(
        fixture_row(),
        score_row(
            "dated",
            "Alpha",
            "Delta",
            Date=DAY,
            Time="",
            ResultAvailableAt="2024-02-10T14:00:00Z",
            ResultEventAt="",
        ),
        score_row(
            "known",
            "Alpha",
            "Gamma",
            Date=DAY,
            ResultAvailableAt="2024-02-10T14:00:00Z",
            ResultEventAt="2024-02-10T13:50:00Z",
        ),
        score_row(
            "future",
            "Beta",
            "Zeta",
            Date="2024-02-11",
            ResultAvailableAt="",
            ResultEventAt="",
            ResultEvidence="",
        ),
    )
    match = scenario.data("future")
    with scenario.engine.begin() as conn:
        insert(
            conn,
            "match_results",
            {
                **{
                    key: item
                    for key, item in match["results"][0].items()
                    if key
                    in {
                        "namespace",
                        "match_id",
                        "raw_id",
                        "local_date",
                        "source_timezone",
                        "kickoff_utc",
                        "goals_home",
                        "goals_away",
                        "status",
                        "observed_at",
                    }
                },
                "revision": 2,
                "available_at": stamp("2024-02-10T14:00:00Z"),
                "evidence": "forged test timestamp",
                "availability_basis": "PUBLISHED",
            },
        )
    result = scenario.pit("2024-02-10T19:00:00Z")
    assert [row["match_id"] for row in result["results"]] == [scenario.data("known")["id"]]
    assert result["visible_exclusion_counts"]["future_or_unresolved_chronology"] == 2
    assert scenario.data("dated")["schedule"][0]["kickoff_utc"] is None
    scenario.ingest(fixture_row("virtual", "Beta", "Epsilon", Time=""))
    assert scenario.pit("2024-02-10T00:00:00Z", target="virtual")["target"]["virtual_date_cutoff"]
    with pytest.raises(InputError, match="PIT_AFTER_KICKOFF"):
        scenario.pit("2024-02-10T00:00:00.000001Z", target="virtual")


def test_PIT04_conservative_bound_and_unknown_publication(scenario: Scenario) -> None:
    a = score_row(
        "assumed", "Beta", "Gamma", ResultAvailableAt="", ResultEvidence="", ResultEventAt=""
    )
    b = score_row(
        "unknown", "Alpha", "Gamma", ResultAvailableAt="", ResultEvidence="", ResultEventAt=""
    )
    raw = list(CsvAdapter().records(csv_bytes(a, b), scenario.manifest))
    manifest = scenario.manifest.model_copy(
        update={
            "conservative_approval": "fixture approval",
            "conservative_rows": [json_hash(raw[0].cells)],
        }
    )
    scenario.ingest(fixture_row(), a, b, manifest=manifest)
    before = scenario.pit("2024-02-09T23:59:59.999999Z", policy="p1-v1")
    assert before["results"] == []
    at = scenario.pit("2024-02-10T00:00:00Z", policy="p1-v1")
    assert len(at["results"]) == 1
    assert at["results"][0]["availability_basis"] == "CONSERVATIVE_ASSUMPTION"
    assert at["results"][0]["policy_version"] == "p1-v1"
    assert scenario.pit("2024-02-10T00:00:00Z")["results"] == []


def test_PIT05_revisions_and_actual_first_observation(scenario: Scenario) -> None:
    original = score_row(
        "a",
        "Alpha",
        "Gamma",
        Date="2024-02-01",
        ResultAvailableAt="2024-02-01T14:00:00Z",
        ResultEventAt="",
    )
    scenario.ingest(fixture_row(), original, observed=stamp("2024-02-02T00:00:00Z"))
    cutoff = "2024-02-04T00:00:00Z"
    prior = scenario.pit(cutoff)
    updated = original | {
        "FTHG": "1",
        "FTR": "H",
        "RevisionEvidence": "source correction verified",
        "ResultAvailableAt": "",
        "ResultEvidence": "",
    }
    scenario.ingest(updated, observed=stamp("2024-02-05T00:00:00Z"))
    assert scenario.pit(cutoff)["input_sha256"] == prior["input_sha256"]
    at = scenario.pit("2024-02-05T00:00:00Z")
    assert at["results"][0]["goals_home"] == 1
    assert at["results"][0]["availability_basis"] == "FIRST_OBSERVED"
    assert at["results"][0]["available_at"] == stamp("2024-02-05T00:00:00Z")
    ids = tuple(r["id"] for r in prior["results"])
    assert read_input_refs(scenario.engine, NS, ids) == prior["results"]
    assert len(scenario.data("a")["results"]) == 2


def test_PIT06_live_requires_actual_observation(scenario: Scenario) -> None:
    scenario.ingest(fixture_row(), observed=stamp("2024-02-01T00:00:00Z"))
    scenario.ingest(score_row("late-observation", "Alpha", "Gamma"))
    historical = scenario.pit("2024-02-09T00:00:00Z")
    live = scenario.pit("2024-02-09T00:00:00Z", mode="LIVE")
    assert len(historical["results"]) == 1 and not live["results"]
    assert historical["results"][0]["observed_at"] == OBSERVED


def test_PIT07_future_changes_do_not_alter_frozen_hash(scenario: Scenario) -> None:
    original = fixture_row()
    scenario.ingest(original, score_row("a", "Alpha", "Gamma"))
    cutoff = "2024-02-09T18:00:00Z"
    prior = scenario.pit(cutoff)
    future_aliases = scenario.manifest.model_copy(
        update={
            "mapping_version": "v2",
            "aliases": [*scenario.manifest.aliases, alias("Future Label", "new-team")],
        }
    )
    future = original | {
        "Date": "2024-03-02",
        "ScheduleAvailableAt": "2024-02-20T00:00:00Z",
        "RevisionEvidence": "future reschedule",
    }
    scenario.ingest(
        future,
        fixture_row(
            "future",
            "Future Label",
            "Delta",
            Date="2024-03-03",
            ScheduleAvailableAt="2024-02-20T00:00:00Z",
        ),
        manifest=future_aliases,
    )
    assert scenario.pit(cutoff) == prior
    assert prior["features"][0]["home_goals_for"] == 0


def test_PIT08_categories_and_after_kickoff_refused(
    scenario: Scenario,
    tmp_path: Path,
    api_settings: Settings,
) -> None:
    scenario.ingest(fixture_row(), score_row("a", "Alpha", "Gamma"))
    simulated = Scenario(scenario.engine, tmp_path, "p1-pit08-sim", Namespace.SIMULATED)
    simulated.ingest(fixture_row(), score_row("a", "Alpha", "Gamma"))
    target = scenario.data("target")["id"]
    for namespace in (Namespace.REAL, Namespace.SIMULATED):
        with pytest.raises(InputError, match="PIT_UNKNOWN_TARGET"):
            inspect_pit(
                scenario.engine,
                PitQuery(
                    target_match_id=target,
                    cutoff=stamp("2024-02-10T00:00:00Z"),
                    namespace=namespace,
                ),
            )
    with pytest.raises(InputError, match="PIT_AFTER_KICKOFF"):
        scenario.pit("2024-02-10T19:00:00.000001Z")
    engine = build_engine(api_settings)
    try:
        with engine.connect() as conn:
            assert not rows(conn, "SELECT id FROM fra.matches WHERE namespace<>'REAL'")
    finally:
        engine.dispose()


def test_PIT09_ties_missing_provenance_and_unknown_target_state(scenario: Scenario) -> None:
    a = score_row("a", "Alpha", "Gamma")
    scenario.ingest(fixture_row(), a)
    corrected = a | {"FTHG": "1", "FTR": "H", "RevisionEvidence": "competing evidence"}
    scenario.ingest(corrected)
    query = scenario.pit("2024-02-09T00:00:00Z")
    assert query["results"] == [] and query["visible_exclusion_counts"] == {
        "simultaneous_conflict": 1
    }
    assert scenario.ingest(score_row("bad", "Beta", "Delta", ResultEvidence=""))["issues"] == {
        "INVALID_AVAILABILITY_EVIDENCE": 1,
    }
    scenario.ingest(fixture_row("unproven", "Gamma", "Delta", ScheduleAvailableAt=""))
    with pytest.raises(InputError, match="PIT_UNKNOWN_TARGET_SCHEDULE"):
        scenario.pit("2024-02-09T00:00:00Z", target="unproven")
    scenario.ingest(fixture_row("unknown", "Beta", "Delta", Status="UNKNOWN"))
    with pytest.raises(InputError, match="PIT_UNUSABLE_TARGET_STATUS"):
        scenario.pit("2024-02-09T00:00:00Z", target="unknown")


def test_API01_filter_pagination_and_traceability(
    scenario: Scenario, api_settings: Settings
) -> None:
    report = scenario.ingest(fixture_row(), score_row("a", "Alpha", "Gamma"))
    source = scenario.manifest.source_key
    first = listing(scenario.engine, "matches", NS, 1, league=source)
    second = listing(scenario.engine, "matches", NS, 1, 1, league=source)
    assert first["next_offset"] == 1 and second["next_offset"] is None
    assert first["items"][0]["id"] != second["items"][0]["id"]
    assert (
        len(listing(scenario.engine, "matches", NS, league=source, status="FINISHED")["items"]) == 1
    )
    assert (
        listing(scenario.engine, "quality", NS, source=source)["items"][0]["report"][
            "standard_matches"
        ]
        == report["standard_matches"]
    )
    finished = scenario.data("a")
    assert finished["results"][0]["sha256"] == report["raw_sha256"]
    assert finished["results"][0]["line_number"] == 3
    with TestClient(create_app(api_settings)) as client:
        assert client.get("/api/v1/matches?limit=0").status_code == 422
        assert client.get("/api/v1/matches?status=invalid").status_code == 422
        assert client.get("/api/v1/matches?league=../test").status_code == 422
        assert client.get(f"/api/v1/matches/{finished['id']}").status_code == 404
        for endpoint in ("data-sources", "data-quality", "matches"):
            result = client.get(f"/api/v1/{endpoint}")
            assert result.status_code == 200 and result.json()["items"] == []


def test_D09_persist_raw_for_compose_recreation(importer_engine: Engine) -> None:
    root = Path(os.environ["FRA_RAW_ROOT"])
    scenario = Scenario(importer_engine, root, "p1-persist")
    quality = scenario.ingest(score_row("a", "Alpha", "Beta"))
    assert scenario.store.get(quality["raw_sha256"]) == csv_bytes(score_row("a", "Alpha", "Beta"))


def test_D01_unapproved_source_cannot_write_real(importer_engine: Engine, tmp_path: Path) -> None:
    source = mk_source("p1-unapproved", Namespace.REAL)
    register_source(importer_engine, source)
    draft = Scenario(importer_engine, tmp_path, "p1-fake-source")
    manifest = draft.manifest.model_copy(
        update={
            "source_key": source.source_key,
            "dataset_kind": Namespace.REAL,
        }
    )
    with pytest.raises(InputError, match="SOURCE_NOT_AUTHORIZED"):
        import_csv(importer_engine, draft.store, manifest, csv_bytes(fixture_row()), OBSERVED)


def test_PIT05_future_forged_revision_cannot_shadow_prior_result(scenario: Scenario) -> None:
    # Isolate this test's league from the earlier PIT05 scenario.
    scenario = Scenario(scenario.engine, scenario.store.root, "p1-pit-shadow")
    scenario.ingest(fixture_row(), score_row("a", "Alpha", "Gamma"))
    cutoff = "2024-02-10T18:00:00Z"
    prior = scenario.pit(cutoff)
    match = scenario.data("a")
    template = match["results"][0]
    with scenario.engine.begin() as conn:
        insert(
            conn,
            "match_results",
            {
                **{
                    key: template[key]
                    for key in (
                        "namespace",
                        "match_id",
                        "raw_id",
                        "source_timezone",
                        "status",
                        "observed_at",
                        "availability_basis",
                        "evidence",
                    )
                },
                "revision": 2,
                "goals_home": 10,
                "goals_away": 0,
                "local_date": date(2024, 2, 12),
                "kickoff_utc": stamp("2024-02-12T12:00:00Z"),
                "available_at": stamp("2024-02-10T15:00:00Z"),
            },
        )
    replay = scenario.pit(cutoff)
    assert replay["results"] == prior["results"] and replay["input_sha256"] == prior["input_sha256"]
    assert replay["visible_exclusion_counts"] == {"future_or_unresolved_chronology": 1}
