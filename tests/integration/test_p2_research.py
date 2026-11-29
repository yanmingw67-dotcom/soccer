import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError
from test_p1_history import Scenario, fixture_row, score_row, stamp
from test_p1_history import importer_engine as importer_engine
from test_p1_history import owner_engine as owner_engine

from backend.app.config.settings import Settings
from backend.app.db.connection import build_engine
from backend.app.evaluation.research import evaluate
from backend.app.features.pit import PitQuery
from backend.app.features.training import PublicationCatalog, freeze_training
from backend.app.ingest.contracts import POLICY_VERSION, InputError, Namespace
from backend.app.main import create_app
from backend.app.prediction.research import predict
from backend.app.registry.research import inspect, write

TEST = Namespace.TEST
CODE = "1" * 40
CUTOFF = stamp("2024-02-10T19:00:00Z")
AS_OF = stamp("2024-03-02T00:00:00Z")
CATALOG = PublicationCatalog({})


@pytest.fixture
def worker(api_settings: Settings) -> Iterator[Engine]:
    with worker_engine(api_settings, "modeltest") as engine:
        yield engine


@contextmanager
def worker_engine(api_settings: Settings, role: str) -> Iterator[Engine]:
    settings = api_settings.model_copy(
        update={
            "db_user": f"fra_{role}",
            "db_password": SecretStr(os.environ[f"FRA_{role.upper()}_PASSWORD"]),
        }
    )
    engine = build_engine(settings)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def p2_scenario(importer_engine: Engine, tmp_path: Path) -> Scenario:
    return Scenario(importer_engine, tmp_path, f"p2-{uuid4().hex[:12]}")


def query(s: Scenario) -> PitQuery:
    return PitQuery(target_match_id=s.data("target")["id"], cutoff=CUTOFF, namespace=TEST)


def sample_fixture(s: Scenario) -> None:
    s.ingest(
        score_row(
            "target",
            "Alpha",
            "Beta",
            Date="2024-02-10",
            Time="19:00",
            ResultAvailableAt="2024-02-10T21:00:00Z",
            ResultEventAt="2024-02-10T20:55:00Z",
        ),
        score_row("history", "Alpha", "Gamma", FTHG="2", FTAG="0", FTR="H"),
    )


def test_t01_t02_t03_t04_same_match_future_same_kickoff_live_and_policy(
    p2_scenario: Scenario,
) -> None:
    s = p2_scenario
    sample_fixture(s)
    first = freeze_training(s.engine, query(s), s.manifest.competition_key, CATALOG)
    s.ingest(
        score_row(
            "same-time",
            "Gamma",
            "Delta",
            Date="2024-02-10",
            Time="19:00",
            ResultAvailableAt="2024-02-10T21:00:00Z",
            ResultEventAt="2024-02-10T20:55:00Z",
        ),
        score_row(
            "late",
            "Epsilon",
            "Zeta",
            ResultAvailableAt="2024-02-10T19:00:00.000001Z",
        ),
    )
    updated = freeze_training(s.engine, query(s), s.manifest.competition_key, CATALOG)
    assert first.sha256 == updated.sha256 and len(updated.observations()) == 1
    assert "label" not in updated.content and updated.content["missing"]["xg"]
    with pytest.raises(InputError, match="PIT_D2_NOT_APPROVED"):
        freeze_training(
            s.engine,
            query(s).model_copy(update={"policy_version": POLICY_VERSION}),
            s.manifest.competition_key,
            CATALOG,
        )
    with pytest.raises(InputError, match="PIT_UNKNOWN_TARGET_SCHEDULE"):
        freeze_training(
            s.engine,
            query(s).model_copy(update={"mode": "LIVE"}),
            s.manifest.competition_key,
            CATALOG,
        )
    with pytest.raises(InputError, match="MODEL_TRAINING_FORCE_SAME_COMPETITION"):
        freeze_training(
            s.engine,
            query(s).model_copy(update={"competition_key": "epl"}),
            s.manifest.competition_key,
            CATALOG,
        )


def test_t05_e02_revoke_and_correct_keep_old_frozen(
    p2_scenario: Scenario,
    worker: Engine,
    owner_engine: Engine,
) -> None:
    s = p2_scenario
    sample_fixture(s)
    snap = freeze_training(s.engine, query(s), s.manifest.competition_key, CATALOG)
    prediction = predict(worker, snap, "B0", CODE, 1)
    pre = evaluate(worker, TEST, UUID(prediction["prediction_id"]), AS_OF, CODE)
    match = s.data("history")["results"][0]["id"]
    with owner_engine.begin() as conn:
        conn.execute(
            text("""
            INSERT INTO fra.p2_evidence_revocations (namespace,revision_id,reason)
            VALUES ('TEST',:id,'fixture revocation')
        """),
            {"id": match},
        )
    post = freeze_training(s.engine, query(s), s.manifest.competition_key, CATALOG)
    assert len(snap.observations()) == 1 and not post.observations()
    assert post.sha256 != snap.sha256
    ref = inspect(worker, "feature_snapshots", TEST, UUID(prediction["snapshot_id"]))
    assert ref["content"]["payload"] == snap.content
    revised = score_row(
        "target",
        "Alpha",
        "Beta",
        Date="2024-02-10",
        Time="19:00",
        FTHG="2",
        FTR="H",
        ResultAvailableAt="",
        ResultEventAt="2024-02-10T20:55:00Z",
        RevisionEvidence="verified correction",
    )
    result = s.ingest(revised, observed=stamp("2024-03-03T00:00:00Z"))
    assert result["counts"]["rejected"] == 0
    post_score = evaluate(
        worker, TEST, UUID(prediction["prediction_id"]), stamp("2024-03-04T00:00:00Z"), CODE
    )
    assert post_score["result_id"] != pre["result_id"]
    assert post_score["actual_wdl"] == 0 and pre["actual_wdl"] == 1
    assert evaluate(worker, TEST, UUID(prediction["prediction_id"]), AS_OF, CODE) == pre


def test_db01_namespace_roles_and_db_immutability(
    p2_scenario: Scenario,
    worker: Engine,
    owner_engine: Engine,
    api_settings: Settings,
) -> None:
    s = p2_scenario
    sample_fixture(s)
    pred = predict(
        worker,
        freeze_training(s.engine, query(s), s.manifest.competition_key, CATALOG),
        "B0",
        CODE,
        8,
    )
    with TestClient(create_app(api_settings)) as api:
        assert api.get("/api/v1/research/predictions").status_code == 200
        assert api.get(f"/api/v1/research/predictions/{pred['prediction_id']}").status_code == 404
        assert api.post("/api/v1/research/predictions", json={}).status_code == 405
    api_database = build_engine(api_settings)
    try:
        for role in (api_database, worker, owner_engine):
            for table, method in (
                ("predictions", "DELETE FROM"),
                ("feature_snapshots", "DELETE FROM"),
            ):
                with pytest.raises(SQLAlchemyError), role.begin() as conn:
                    conn.execute(text(f"{method} fra.{table} WHERE namespace='TEST'"))
                with pytest.raises(SQLAlchemyError), role.begin() as conn:
                    conn.execute(text(f"UPDATE fra.{table} SET created_at=created_at"))
    finally:
        api_database.dispose()
    with pytest.raises(SQLAlchemyError), owner_engine.begin() as conn:
        write(
            conn,
            "feature_snapshots",
            Namespace.REAL,
            {
                "tag": "cross-namespace-failure",
            },
            match_id=query(s).target_match_id,
            cutoff=CUTOFF,
        )
    with worker_engine(api_settings, "model") as research, research.connect() as conn:
        for table in ("match_results", "raw_records", "p2_evidence_revocations", "evaluations"):
            for right in ("UPDATE", "INSERT"):
                assert not conn.execute(
                    text("SELECT has_table_privilege(:table,:access)"),
                    {"table": f"fra.{table}", "access": right},
                ).scalar_one()
        assert not conn.execute(
            text("SELECT has_table_privilege('fra.match_results','SELECT')")
        ).scalar_one()


def test_db02_retry_concurrency_and_artifact_integrity(
    p2_scenario: Scenario,
    worker: Engine,
    owner_engine: Engine,
) -> None:
    s = p2_scenario
    sample_fixture(s)
    snapshot = freeze_training(s.engine, query(s), s.manifest.competition_key, CATALOG)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: predict(worker, snapshot, "B0", CODE, 8), range(2)))
    assert results[0]["prediction_id"] == results[1]["prediction_id"]
    assert results[0]["distribution_sha256"] == results[1]["distribution_sha256"]
    identifier = uuid4()
    with owner_engine.begin() as conn:
        conn.execute(
            text("""
            INSERT INTO fra.feature_snapshots(id, namespace, content, sha256, match_id, cutoff)
            VALUES (:id,'TEST','{}',:hash,:match,:cutoff)
        """),
            {
                "id": identifier,
                "hash": "8" * 64,
                "match": query(s).target_match_id,
                "cutoff": datetime.now(UTC),
            },
        )
    with pytest.raises(InputError, match="ARTIFACT_HASH_MISMATCH"):
        inspect(worker, "feature_snapshots", TEST, identifier)


def test_e02_unlabelled_and_nonsettled_prediction_is_retained(
    p2_scenario: Scenario,
    worker: Engine,
) -> None:
    s = p2_scenario
    s.ingest(fixture_row(), score_row("history", "Alpha", "Gamma"))
    fit = freeze_training(s.engine, query(s), s.manifest.competition_key, CATALOG)
    result: dict[str, Any] = predict(worker, fit, "B2", CODE, 14)
    identifier = UUID(result["prediction_id"])
    assert result["effective_family"] == "B0"
    with pytest.raises(InputError, match="EVALUATION_LABEL_NOT_OBSERVED"):
        evaluate(worker, TEST, identifier, AS_OF, CODE)
    s.ingest(
        fixture_row(Status="CANCELLED", RevisionEvidence="cancelled fixture"),
        observed=stamp("2024-03-04T00:00:00Z"),
    )
    with pytest.raises(InputError, match="EVALUATION_STATUS_CANCELLED"):
        evaluate(worker, TEST, identifier, stamp("2024-03-05T00:00:00Z"), CODE)
    assert inspect(worker, "predictions", TEST, identifier)["id"] == identifier
