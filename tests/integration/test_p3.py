"""P3 integration on real PostgreSQL. All sports records in this suite are TEST."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic, sleep
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError
from test_p1_history import Scenario, fixture_row, score_row
from test_p1_history import importer_engine as importer_engine
from test_p2_research import worker_engine

from backend.app.config.settings import Settings
from backend.app.db.connection import build_engine
from backend.app.evaluation.research import evaluate_frozen
from backend.app.experiments.rolling import score_backtest
from backend.app.features.pit import PitQuery
from backend.app.features.training import PublicationCatalog, freeze_training
from backend.app.ingest.contracts import InputError, Namespace, json_hash, json_text
from backend.app.main import create_app
from backend.app.p3 import jobs, read
from backend.app.p3.__main__ import submit_daily
from backend.app.p3.agent import AttemptBudget, FakeProvider, ProviderFault
from backend.app.p3.config import P3Settings, ResearchBatch
from backend.app.p3.evidence import AgentInput, Node
from backend.app.p3.predictor import PredictionRequest, run_models
from backend.app.p3.sources import LotteryFixture, candidates, review_link, store
from backend.app.p3.worker import AgentWorker, TrustedWorker
from backend.app.registry.research import address, write_training_snapshot
from backend.app.registry.research import read as read_artifact

NS = Namespace.TEST
TOKEN = "test-only-" + uuid4().hex
CONFIG = P3Settings(namespace=NS, web_token=SecretStr(TOKEN))


def seed(engine: Engine, root: Path) -> tuple[Scenario, list[UUID], datetime]:
    current = datetime.now(UTC)
    future = (current + timedelta(minutes=100)).replace(second=0, microsecond=0)
    past = current - timedelta(days=5)
    scenario = Scenario(engine, root, f"p3-{uuid4().hex[:12]}")
    scenario.manifest = scenario.manifest.model_copy(update={
        "season_key": "test-p3", "starts_on": (current - timedelta(days=30)).date(),
        "ends_on": (current + timedelta(days=30)).date(), "source_timezone": "UTC",
        "aliases": [
            alias.model_copy(update={"valid_to": (current + timedelta(days=30)).date()})
            for alias in scenario.manifest.aliases
        ],
    })
    future_fields = {
        "Date": future.date().isoformat(), "Time": future.strftime("%H:%M"),
        "ScheduleAvailableAt": (current - timedelta(days=3)).isoformat(),
    }
    outcome = scenario.ingest(
        fixture_row("alpha-beta", "Alpha", "Beta", **future_fields),
        fixture_row("gamma-delta", "Gamma", "Delta", **future_fields),
        score_row("alpha-gamma", "Alpha", "Gamma", Date=past.date().isoformat(),
                  Time="12:00", FTHG="3", FTAG="1", FTR="H",
                  ScheduleAvailableAt=(past - timedelta(days=1)).isoformat(),
                  ResultAvailableAt=f"{past.date()}T14:00:00Z",
                  ResultEventAt=f"{past.date()}T13:55:00Z"),
        score_row("delta-beta", "Delta", "Beta", Date=past.date().isoformat(),
                  Time="12:00", FTHG="0", FTAG="1", FTR="A",
                  ScheduleAvailableAt=(past - timedelta(days=1)).isoformat(),
                  ResultAvailableAt=f"{past.date()}T14:00:00Z",
                  ResultEventAt=f"{past.date()}T13:55:00Z"),
        observed=current - timedelta(seconds=3),
    )
    assert outcome["counts"]["source_rows"] == 4 and outcome["counts"]["rejected"] == 0, outcome
    return scenario, [scenario.data(key)["id"] for key in ("alpha-beta", "gamma-delta")], future


def headers(token: str = TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Origin": CONFIG.origin}


def request(match: UUID, *, ai: bool = True, key: str | None = None) -> jobs.JobSubmission:
    return jobs.JobSubmission(kind="MATCH_RESEARCH", match_ids=(match,), ai=ai,
                              idempotency_key=key or uuid4().hex)


def operator(engine: Engine, source: str, kind: str) -> None:
    with engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO fra.p3_sources(namespace,source,kind,permission_ref,enabled,llm_allowed)
            VALUES ('TEST',:source,:kind,'synthetic fixture',true,true)
        """), {"source": source, "kind": kind})


def pg_enabled() -> None:
    if "FRA_AGENT_PASSWORD" not in os.environ:
        pytest.skip("Run scripts/verify-p3.sh for dedicated P3 PostgreSQL logins")


def test_p3_models_browser_contract_and_all_nodes(
    api_settings: Settings, importer_engine: Engine, tmp_path: Path,
) -> None:
    pg_enabled()
    scenario, ids, _ = seed(importer_engine, tmp_path)
    with (
        worker_engine(api_settings, "p3_trusted") as trusted,
        worker_engine(api_settings, "agent") as agent,
        worker_engine(api_settings, "modeltest") as model,
    ):
        runner = TrustedWorker(trusted, importer_engine, CONFIG, lambda req: run_models(model, req))
        examine = AgentWorker(agent, CONFIG)
        app = create_app(api_settings, p3=CONFIG, test_history=importer_engine)
        with TestClient(app) as client:
            assert client.get("/api/v1/sources/status").status_code == 401
            assert client.get("/api/v1/sources/status", headers=headers()).json()["items"] == []
            bad = request(ids[0]).model_dump(mode="json") | {"metrics": {"nll": 0}}
            assert client.post("/api/v1/jobs", json=bad, headers=headers()).status_code == 422
            assert client.post("/api/v1/jobs", json=bad, headers={
                "Authorization": f"Bearer {TOKEN}", "Origin": "https://example.test",
            }).status_code == 403
            ans = client.post("/api/v1/jobs", json=request(ids[0]).model_dump(mode="json"),
                              headers=headers())
            assert ans.status_code == 202
            identifier = ans.json()["id"]
            assert runner.process()
            prepared = client.get(f"/api/v1/jobs/{identifier}", headers=headers()).json()
            assert prepared["items"][0]["state"] == "READY", json_text(prepared)
            assert examine.process() and runner.process()
            job = client.get(f"/api/v1/jobs/{identifier}", headers=headers()).json()
            assert job["state"] == "SUCCEEDED", job
            run_id = UUID(job["items"][0]["id"])
            report = client.get(f"/api/v1/research/runs/{run_id}", headers=headers()).json()
            assert report["body"]["status"] == "EVIDENCE_INSUFFICIENT"
            assert report["namespace"] == "TEST"
            assert {c["node"] for c in report["body"]["claims"]} == {
                "FORM", "SQUAD", "TACTICS", "SYNTHESIS",
            }
            assert any(c["kind"] == "FACT" for c in report["body"]["claims"])
            with trusted.connect() as conn:
                assert conn.execute(text("""
                    SELECT count(*) FROM fra.p3_attempts WHERE item_id=:id AND provider='FAKE'
                """), {"id": run_id}).scalar_one() == 4
            cutoff = datetime.fromisoformat(report["cutoff"])
            frozen = freeze_training(
                importer_engine, PitQuery(target_match_id=ids[0], cutoff=cutoff,
                                          mode="LIVE", namespace=NS),
                scenario.manifest.competition_key, PublicationCatalog.load(CONFIG.receipts),
            )
            verified = run_models(model, PredictionRequest(code_commit=CONFIG.code_commit,
                                                            snapshot=frozen.envelope))
            for family in ("B0", "B1", "B2"):
                body = report["body"]["predictions"][family]
                assert body["distribution_sha256"] == verified[family]["distribution_sha256"]
                assert body["parameters_sha256"] == verified[family]["parameters_sha256"]
            wrong = frozen.envelope.model_copy(update={
                "features": frozen.envelope.features.model_copy(update={
                    "target": frozen.envelope.features.target.model_copy(
                        update={"match_id": ids[1]},
                    )
                })
            })
            with pytest.raises(InputError, match="P3_SNAPSHOT_UNAUTHORIZED"):
                run_models(model, PredictionRequest(
                    code_commit=CONFIG.code_commit, snapshot=wrong,
                ))
            for updates in ({"namespace": Namespace.REAL}, {"cutoff": cutoff - timedelta(hours=1)}):
                altered = frozen.envelope.model_copy(update={
                    "features": frozen.envelope.features.model_copy(update={
                        "target": frozen.envelope.features.target.model_copy(update=updates),
                    })
                })
                with pytest.raises(InputError, match="P3_SNAPSHOT_UNAUTHORIZED"):
                    run_models(model, PredictionRequest(
                        code_commit=CONFIG.code_commit, snapshot=altered,
                    ))
            expired_cutoff = cutoff - timedelta(hours=1)
            original = frozen.envelope.features
            expired_target = original.target.model_copy(update={"cutoff": expired_cutoff})
            expired = frozen.envelope.model_copy(update={
                "features": original.model_copy(update={"target": expired_target}),
            })
            payload = expired.model_dump(mode="json")
            links = {"match_id": ids[0], "cutoff": expired_cutoff}
            sha, _ = address("feature_snapshots", NS, {"links": links, "payload": payload})
            with trusted.begin() as conn:
                old_id = write_training_snapshot(conn, NS, payload, **links)
                conn.execute(text("""
                    INSERT INTO fra.p3_proofs(snapshot_id,namespace,match_id,cutoff,kickoff,
                      deadline,sha256,mode,policy,admission_version,created_at)
                    VALUES (:id,'TEST',:match,:cutoff,:kickoff,:deadline,:sha,
                      'LIVE','p1-strict-v1','p3-pit-v1',:cutoff)
                """), dict(id=old_id, match=ids[0], cutoff=expired_cutoff,
                           kickoff=expired_target.schedule.kickoff_utc,
                           deadline=expired_cutoff + timedelta(minutes=1), sha=sha))
            with pytest.raises(InputError, match="P3_SNAPSHOT_UNAUTHORIZED"):
                run_models(model, PredictionRequest(
                    code_commit=CONFIG.code_commit, snapshot=expired,
                ))
            assert not runner.process()
            assert client.get("/api/v1/research/predictions").status_code == 404


def test_p3_roles_and_concurrent_fence(
    api_settings: Settings, importer_engine: Engine, tmp_path: Path,
) -> None:
    pg_enabled()
    _, ids, _ = seed(importer_engine, tmp_path)
    api = build_engine(api_settings)
    req = request(ids[0])
    with (
        worker_engine(api_settings, "p3_trusted") as trusted,
        worker_engine(api_settings, "agent") as agent,
        worker_engine(api_settings, "modeltest") as model,
    ):
        for engine, table in (
            (agent, "fra.match_results"), (agent, "fra.evaluations"),
            (agent, "fra.feature_snapshots"), (agent, "fra.p3_raw"),
            (agent, "fra.predictions"), (agent, "fra.p3_proofs"),
        ):
            with engine.connect() as conn, pytest.raises(SQLAlchemyError):
                conn.exec_driver_sql(f"SELECT * FROM {table} LIMIT 1")
        for engine in (api, agent, model):
            with engine.connect() as conn:
                assert not conn.exec_driver_sql("""
                    SELECT has_table_privilege(current_user,'fra.p3_proofs','INSERT')
                """).scalar_one()
        with ThreadPoolExecutor(max_workers=8) as pool:
            assert len(set(pool.map(lambda _: jobs.create_job(api, CONFIG, req), range(8)))) == 1
        with pytest.raises(InputError, match="P3_IDEMPOTENCY_CONFLICT"):
            jobs.create_job(api, CONFIG, req.model_copy(update={"match_ids": (ids[1],)}))
        with pytest.raises(InputError, match="P3_QUEUE_FULL"):
            jobs.create_job(api, CONFIG.model_copy(update={"queue_limit": 1}), request(ids[1]))
        first = jobs.claim(trusted, CONFIG, agent=False)
        assert first is not None
        with trusted.begin() as conn:
            conn.execute(text("UPDATE fra.p3_items SET lease_until=now() WHERE id=:id"),
                         {"id": first["id"]})
        second = jobs.claim(trusted, CONFIG, agent=False)
        assert second is not None and first["id"] == second["id"]
        assert second["attempt"] == first["attempt"] + 1
        with trusted.begin() as conn:
            assert not jobs.fenced(conn, first, "RUNNING")
            jobs.transition(conn, second, "CANCELLED")
    api.dispose()


def test_p3_lottery_identity_versions_and_missing_authorization(
    api_settings: Settings,
) -> None:
    pg_enabled()
    with worker_engine(api_settings, "p3_trusted") as trusted:
        source = "lottery-" + uuid4().hex[:12]
        row: dict[str, Any] = {
            "kind": "LOTTERY", "product": "CN_SPORTS_LOTTERY_FOOTBALL",
            "business_date": "2026-09-01", "official_number": "周二001",
            "source_event_id": "same", "league": "测试联赛", "home": "甲队", "away": "乙队",
            "kickoff": "2026-09-01T18:30:00Z", "sale": "OPEN", "status": "SCHEDULED",
        }
        raw = json_text([row]).encode()
        with trusted.begin() as conn, pytest.raises(InputError, match="P3_SOURCE_UNAUTHORIZED"):
            store(conn, NS, source, raw)
        operator(trusted, source, "LOTTERY")
        with trusted.begin() as conn:
            assert store(conn, NS, source, raw) == 1
            assert store(conn, NS, source, raw) == 0
            assert store(conn, NS, source, json_text([
                row | {"business_date": "2026-09-08"},
                row | {"sale": "CLOSED", "status": "POSTPONED"},
            ]).encode()) == 2
            assert store(conn, NS, source, raw) == 1
        fixtures = [row for row in read.lottery(trusted, NS, None, 200, 0)
                    if row["source"] == source]
        assert len(fixtures) == 2
        assert {row["body"]["sale"] for row in fixtures} == {"OPEN"}
        assert all(row["state"] == "UNMATCHED" for row in fixtures)

        with trusted.begin() as conn:
            conn.execute(text("UPDATE fra.p3_sources SET enabled=false WHERE source=:source"),
                         {"source": source})


def test_p3_exact_association_requires_unique_context(
    importer_engine: Engine, tmp_path: Path,
) -> None:
    scenario, ids, future = seed(importer_engine, tmp_path)
    raw = {
        "kind": "LOTTERY", "product": "CN_SPORTS_LOTTERY_FOOTBALL",
        "business_date": future.date(), "official_number": "周一001",
        "source_event_id": "test-1", "league": "测试联赛",
        "competition": scenario.manifest.competition_key, "season": scenario.manifest.season_key,
        "home": "ＡＬＰＨＡ", "away": "Beta", "kickoff": future,
        "sale": "OPEN", "status": "SCHEDULED",
    }
    stamp = datetime.now(UTC)
    with importer_engine.connect() as conn:
        assert candidates(
            conn, NS, scenario.manifest.source_key, LotteryFixture.model_validate(raw), stamp
        ) == [ids[0]]
        for alternate in (
            {"home": "Gamma"}, {"stage": "cup-group"}, {"season": "unknown"},
            {"kickoff": future + timedelta(minutes=10)}, {"competition": None},
        ):
            assert not candidates(
                conn, NS, scenario.manifest.source_key,
                LotteryFixture.model_validate(raw | alternate), stamp,
            )


def test_p3_late_evidence_deadline_and_forged_evaluation(
    api_settings: Settings, importer_engine: Engine, tmp_path: Path,
) -> None:
    pg_enabled()
    scenario, ids, future = seed(importer_engine, tmp_path)
    source = "factors-" + uuid4().hex[:12]
    with (
        worker_engine(api_settings, "p3_trusted") as trusted,
        worker_engine(api_settings, "agent") as agent,
        worker_engine(api_settings, "modeltest") as model,
    ):
        operator(trusted, source, "FIXTURE")
        evidence = {
            "kind": "FACTOR", "source_event_id": "starter", "match_id": ids[0],
            "team_id": scenario.data("alpha-beta")["home_id"], "player_id": uuid4(),
            "factor": "LINEUP", "event_at": datetime.now(UTC) - timedelta(minutes=1),
            "value": "EXPECTED_STARTER",
        }
        with trusted.begin() as conn:
            assert store(conn, NS, source, json_text([evidence, evidence | {
                "source_event_id": "news", "factor": "NEWS", "value": "QUALIFICATION_POSSIBLE",
            }]).encode()) == 2
        tactic = evidence | {
            "source_event_id": "revoked", "factor": "TACTICS", "value": "PRESSING",
        }
        with trusted.begin() as conn:
            assert store(conn, NS, source, json_text([tactic]).encode()) == 1
            assert store(conn, NS, source, json_text([tactic | {"revoked": True}]).encode()) == 1
            assert store(conn, NS, source, json_text([evidence | {
                "source_event_id": "wrong-target", "match_id": ids[1],
            }]).encode()) == 1
        job = jobs.create_job(trusted, CONFIG, request(ids[0]))
        with trusted.begin() as conn:
            assert store(conn, NS, source, json_text([evidence | {
                "value": "CONFIRMED_STARTER",
            }]).encode()) == 1
        worker = TrustedWorker(trusted, importer_engine, CONFIG, lambda req: run_models(model, req))
        assert worker.process()
        prepared = jobs.detail(trusted, CONFIG, job)
        assert prepared["items"][0]["state"] == "READY", json_text(prepared)
        assert AgentWorker(agent, CONFIG).process() and worker.process()
        item = jobs.detail(trusted, CONFIG, job)["items"][0]
        frozen = read.report(trusted, NS, item["id"])
        claims = frozen["body"]["claims"]
        assert any(row["node"] == "SQUAD" and row["kind"] == "UNKNOWN" for row in claims)
        assert not any(row.get("values", {}).get("value") == "CONFIRMED_STARTER" for row in claims)
        assert not any(row.get("factor") == "NEWS" for row in claims)
        assert not any(row.get("factor") == "TACTICS" for row in claims)
        lineups = [row for row in frozen["body"]["evidence"] if row["factor"] == "LINEUP"]
        assert len(lineups) == 1 and lineups[0]["values"]["value"] == "EXPECTED_STARTER"
        prediction_id = UUID(frozen["body"]["predictions"]["B0"]["prediction_id"])
        with model.connect() as conn, pytest.raises(
            InputError, match="EVALUATION_PREDICTION_NOT_AUTHORITATIVE",
        ):
            authoritative = read_artifact(conn, "predictions", NS, prediction_id)
            evaluate_frozen(conn, NS, authoritative | {"metrics": {"nll": 0}},
                            datetime.now(UTC), CONFIG.code_commit)

        blocked = jobs.create_job(trusted, CONFIG, request(ids[1]))
        with trusted.begin() as conn:
            changed = {"kind": "FIXTURE", "source_event_id": "postponed", "match_id": ids[1],
                       "local_date": future.date(), "kickoff": None, "status": "POSTPONED"}
            assert store(conn, NS, source, json_text([changed]).encode()) == 1
        assert worker.process()
        result = jobs.detail(trusted, CONFIG, blocked)["items"][0]
        assert (result["state"], result["error_code"]) == ("BLOCKED", "P3_SCHEDULE_CHANGED")
        with pytest.raises(InputError, match="P3_REPORT_UNKNOWN"):
            read.report(trusted, NS, result["id"])
        with trusted.begin() as conn:
            conn.execute(text("UPDATE fra.p3_sources SET enabled=false WHERE source=:source"),
                         {"source": source})
        deadline_job = jobs.create_job(trusted, CONFIG, request(ids[1], ai=False))
        with trusted.begin() as conn:
            conn.execute(text("""
                UPDATE fra.p3_items SET cutoff=:kickoff WHERE job_id=:id
            """), {"kickoff": future, "id": deadline_job})
        assert worker.process()
        expired = jobs.detail(trusted, CONFIG, deadline_job)["items"][0]
        assert (expired["state"], expired["error_code"]) == ("EXPIRED", "P3_DEADLINE")


def test_p3_provider_failure_preserves_statistical_report_and_bounds_attempts(
    api_settings: Settings, importer_engine: Engine, tmp_path: Path,
) -> None:
    pg_enabled()
    _, ids, _ = seed(importer_engine, tmp_path)

    class TemporarilyUnavailable(FakeProvider):
        def complete(self, prompt: str) -> tuple[str, int, int]:
            raise ProviderFault("P3_PROVIDER_TRANSIENT", retryable=True)

    with (
        worker_engine(api_settings, "p3_trusted") as trusted,
        worker_engine(api_settings, "agent") as agent,
        worker_engine(api_settings, "modeltest") as model,
    ):
        job = jobs.create_job(trusted, CONFIG, request(ids[0]))
        runner = TrustedWorker(trusted, importer_engine, CONFIG, lambda req: run_models(model, req))
        assert runner.process()
        broken = AgentWorker(agent, CONFIG, lambda _: TemporarilyUnavailable())
        assert broken.process() and runner.process()
        item = jobs.detail(trusted, CONFIG, job)["items"][0]
        assert item["state"] == "PARTIAL"
        report = read.report(trusted, NS, item["id"])["body"]
        assert report["status"] == "CALL_FAILED"
        assert report["limitations"] == ["P3_PROVIDER_TRANSIENT"]
        assert set(report["predictions"]) == {"B0", "B1", "B2"}
        assert report["provider_usage"][0]["calls"] == 8
        assert report["provider_usage"][0]["unknown_usage"] == 8
        assert not broken.process()


def test_p3_daily_duplicate_and_market_cutoff(
    api_settings: Settings, importer_engine: Engine, tmp_path: Path,
) -> None:
    pg_enabled()
    scenario, ids, kickoff = seed(importer_engine, tmp_path)
    source = "calendar-" + uuid4().hex[:12]
    with (
        worker_engine(api_settings, "p3_trusted") as trusted,
        worker_engine(api_settings, "agent") as agent,
        worker_engine(api_settings, "modeltest") as model,
    ):
        operator(trusted, source, "LOTTERY")
        match_day = kickoff.date().isoformat()
        event = {
            "kind": "LOTTERY", "product": "CN_SPORTS_LOTTERY_FOOTBALL",
            "business_date": match_day, "official_number": "周一001", "source_event_id": "fixture",
            "league": "测试联赛", "home": "Alpha", "away": "Beta", "kickoff": kickoff,
            "season": scenario.manifest.season_key, "sale": "OPEN", "status": "SCHEDULED",
        }
        market = {
            "kind": "MARKET", "business_date": match_day, "source_event_id": "fixture",
            "play": "WDL", "unit": "SP", "batch": "1",
            "options": {"H": "2.0", "D": "3.0", "A": "4.0"},
        }
        with trusted.begin() as conn:
            assert store(conn, NS, source, json_text([event, market]).encode()) == 2
            event_key = f"{match_day}:fixture"
            review_link(conn, NS, source, event_key, ids[0], "TEST first review")
            review_link(conn, NS, source, event_key, None, "TEST revoke")
            review_link(conn, NS, source, event_key, ids[0], "TEST reviewed restore")
            with pytest.raises(InputError, match="P3_MATCH_UNKNOWN"):
                review_link(conn, NS, source, event_key, uuid4(), "TEST no such match")
            audit = conn.execute(text("""
                SELECT state,actor FROM fra.p3_links WHERE source=:source ORDER BY id
            """), {"source": source}).all()
            assert audit[-3:] == [
                ("MATCHED", "operator"), ("REVOKED", "operator"), ("MATCHED", "operator"),
            ]
        with ThreadPoolExecutor(max_workers=2) as pool:
            scheduled = list(pool.map(lambda _: submit_daily(trusted, CONFIG), range(2)))
        assert len(set(scheduled)) == 1
        with trusted.begin() as conn:
            assert store(conn, NS, source, json_text([market | {
                "options": {"H": "1.9", "D": "3.2", "A": "4.2"},
            }]).encode()) == 1
        runner = TrustedWorker(trusted, importer_engine, CONFIG, lambda req: run_models(model, req))
        assert runner.process() and AgentWorker(agent, CONFIG).process() and runner.process()
        entity = jobs.detail(trusted, CONFIG, UUID(scheduled[0]))["items"][0]
        body = read.report(trusted, NS, entity["id"])["body"]
        assert len(body["lottery"]) == len(body["market"]) == 1
        assert body["market"][0]["body"]["options"] == market["options"]
        assert body["market"][0]["body"]["complete"]
        with trusted.begin() as conn:
            conn.execute(text("UPDATE fra.p3_sources SET enabled=false WHERE source=:source"),
                         {"source": source})


def test_p3_sigkill_resumes_checkpoint_without_duplicate_calls(
    api_settings: Settings, importer_engine: Engine, tmp_path: Path,
) -> None:
    pg_enabled()
    _, ids, _ = seed(importer_engine, tmp_path)
    with (
        worker_engine(api_settings, "p3_trusted") as trusted,
        worker_engine(api_settings, "agent") as agent,
        worker_engine(api_settings, "modeltest") as model,
    ):
        job = jobs.create_job(trusted, CONFIG, request(ids[0]))
        runner = TrustedWorker(trusted, importer_engine, CONFIG, lambda req: run_models(model, req))
        assert runner.process()
        marker = tmp_path / "checkpoint.json"
        scenario = """
import sys
from pathlib import Path
from threading import Event
from sqlalchemy import text
from backend.app.config.settings import Settings
from backend.app.db.connection import build_engine
from backend.app.ingest.contracts import Namespace, json_text
from backend.app.p3.config import P3Settings, ResearchBatch
from backend.app.p3.evidence import AgentInput, Node
from backend.app.p3.jobs import claim

engine = build_engine(Settings())
item = claim(engine, P3Settings(namespace=Namespace.TEST), agent=True)
with engine.begin() as conn:
    conn.execute(text(
        "INSERT INTO fra.p3_checkpoints(item_id,attempt,node,body) "
        "VALUES (:id,:attempt,'FORM', CAST(:body AS jsonb))"
    ), item | {"body": json_text({"node": "FORM", "selections": [], "error": None})})
Path(sys.argv[1]).write_text(json_text(item))
Event().wait(60)
"""
        env = os.environ | {
            "FRA_DB_USER": "fra_agent", "FRA_DB_PASSWORD": os.environ["FRA_AGENT_PASSWORD"],
        }
        with subprocess.Popen(
            [sys.executable, "-c", scenario, str(marker)], env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        ) as worker:
            limit = monotonic() + 8
            while not marker.exists() and worker.poll() is None and monotonic() < limit:
                sleep(.05)
            if worker.poll() is None:
                worker.kill()
            output, _ = worker.communicate(timeout=8)
            assert marker.exists() and worker.returncode == -9, output
        crashed = json.loads(marker.read_text())
        with trusted.begin() as conn:
            conn.execute(text("""
                UPDATE fra.p3_items SET lease_until=clock_timestamp()
                WHERE id=:id
            """), {"id": crashed["id"]})
        assert AgentWorker(agent, CONFIG).process() and runner.process()
        item = jobs.detail(trusted, CONFIG, job)["items"][0]
        assert item["attempt"] == crashed["attempt"] + 1 and item["state"] == "SUCCEEDED"
        report = read.report(trusted, NS, item["id"])["body"]
        assert report["provider_usage"][0]["calls"] == 3
        assert not runner.process()


def test_p3_evaluator_rejects_caller_supplied_cohort(api_settings: Settings) -> None:
    pg_enabled()
    manifest = json.loads(Path("docs/experiments/p2-baseline-manifest.json").read_bytes())
    caller_queue = [{"id": str(uuid4())}]
    incoming = {
        "kind": "header", "protocol": "p2-r1", "manifest": manifest,
        "queue": caller_queue, "queue_sha256": json_hash(caller_queue),
        "code_commit": CONFIG.code_commit,
    }
    with worker_engine(api_settings, "eval") as engine, pytest.raises(
        InputError, match="BACKTEST_EXCHANGE_QUEUE_NOT_AUTHORITATIVE",
    ):
        score_backtest(engine, iter([incoming]), Namespace.REAL)


def test_p3_daily_quota_is_atomic_across_agent_connections(
    api_settings: Settings, importer_engine: Engine, tmp_path: Path,
) -> None:
    pg_enabled()
    _, ids, _ = seed(importer_engine, tmp_path)
    with (
        worker_engine(api_settings, "p3_trusted") as trusted,
        worker_engine(api_settings, "agent") as agent,
        worker_engine(api_settings, "modeltest") as model,
    ):
        request_id = jobs.create_job(trusted, CONFIG, request(ids[0]))
        runner = TrustedWorker(trusted, importer_engine, CONFIG, lambda req: run_models(model, req))
        assert runner.process()
        claimed = jobs.claim(agent, CONFIG, agent=True)
        assert claimed is not None
        with agent.connect() as conn:
            payload = conn.execute(text("""
                SELECT body FROM fra.p3_agent_inputs WHERE item_id=:id
            """), {"id": claimed["id"]}).scalar_one()
        inputs = AgentInput.model_validate(payload)
        with trusted.connect() as conn:
            calls = conn.exec_driver_sql("SELECT count(*) FROM fra.p3_attempts").scalar_one()
        budget = CONFIG.model_copy(update={
            "daily_calls": calls + 1, "daily_tokens": 300,
            "daily_cost_micros": 50, "call_cost_micros": 50,
        })
        persistent = AttemptBudget(agent, budget)

        def reserve(node: Node) -> UUID | str:
            try:
                return persistent.reserve(
                    inputs, claimed["attempt"], node, FakeProvider(), 300,
                )
            except InputError as error:
                return error.code

        nodes: tuple[Node, Node] = ("FORM", "SQUAD")
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcome = list(pool.map(reserve, nodes))
        assert sum(isinstance(row, UUID) for row in outcome) == 1
        assert outcome.count("P3_DAILY_BUDGET_EXHAUSTED") == 1
        item = jobs.detail(trusted, CONFIG, request_id)["items"][0]
        assert item["state"] == "AGENT"
        with trusted.begin() as conn:
            assert jobs.fenced(conn, claimed, "AGENT")
            jobs.transition(conn, claimed, "CANCELLED")


@pytest.mark.parametrize("ceiling", ["calls", "tokens", "cost_micros"])
def test_p3_batch_budget_survives_old_day_and_new_worker(
    api_settings: Settings, importer_engine: Engine, tmp_path: Path, ceiling: str,
) -> None:
    pg_enabled()
    _, ids, _ = seed(importer_engine, tmp_path)
    with (
        worker_engine(api_settings, "p3_trusted") as trusted,
        worker_engine(api_settings, "agent") as agent,
        worker_engine(api_settings, "modeltest") as model,
    ):
        runner = TrustedWorker(trusted, importer_engine, CONFIG, lambda req: run_models(model, req))
        accepted = {match: "batch-" + uuid4().hex for match in ids[:2]}
        config = CONFIG.model_copy(update={
            "daily_calls": 10000, "daily_tokens": 1000000, "daily_cost_micros": 1000000,
            "max_input_tokens": 6000, "max_output_tokens": 750, "call_cost_micros": 18000,
            "research_batch": ResearchBatch.model_validate({
                "jobs": accepted, **({"calls": 24, "tokens": 162000, "cost_micros": 432000} |
                    {ceiling: {"calls": 1, "tokens": 6750, "cost_micros": 18000}[ceiling]}),
            }),
        })

        def prepare(match: UUID, key: str) -> tuple[dict[str, Any], AgentInput]:
            jobs.create_job(trusted, CONFIG, request(match, key=key))
            assert runner.process()
            claimed = jobs.claim(agent, CONFIG, agent=True)
            assert claimed is not None
            with agent.connect() as conn:
                payload = conn.execute(text("""
                    SELECT body FROM fra.p3_agent_inputs WHERE item_id=:id
                """), {"id": claimed["id"]}).scalar_one()
            return claimed, AgentInput.model_validate(payload)

        def cancel(claimed: dict[str, Any]) -> None:
            with trusted.begin() as conn:
                jobs.transition(conn, claimed, "CANCELLED")

        first, inputs = prepare(ids[0], accepted[ids[0]])
        attempt = AttemptBudget(agent, config).reserve(
            inputs, first["attempt"], "FORM", FakeProvider(), 300,
        )
        with agent.begin() as conn:
            before = conn.execute(text("""
                UPDATE fra.p3_attempts SET at=clock_timestamp()-interval '2 days' WHERE id=:id
                RETURNING reserved_tokens,reserved_cost_micros,outcome
            """), {"id": attempt}).one()
        assert tuple(before) == (6750, 18000, "USAGE_UNKNOWN")
        cancel(first)

        wrong, inputs = prepare(ids[1], "not-approved-" + uuid4().hex)
        with pytest.raises(InputError, match="P3_BATCH_JOB_NOT_AUTHORIZED"):
            AttemptBudget(agent, config).reserve(
                inputs, wrong["attempt"], "FORM", FakeProvider(), 300,
            )
        cancel(wrong)
        other, inputs = prepare(ids[1], accepted[ids[1]])
        with pytest.raises(InputError, match="P3_BATCH_BUDGET_EXHAUSTED"):
            AttemptBudget(agent, config).reserve(
                inputs, other["attempt"], "SQUAD", FakeProvider(), 300,
            )
        cancel(other)
