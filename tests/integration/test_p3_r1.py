"""P3-R1 uses the actual PostgreSQL roles and only explicitly TEST records."""

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import Engine, text
from test_p1_history import Scenario, fixture_row
from test_p1_history import importer_engine as importer_engine
from test_p2_research import worker_engine
from test_p3 import CONFIG, NS, operator, pg_enabled, request, seed

from backend.app.config.settings import Settings
from backend.app.db.history import one
from backend.app.features.pit import PitQuery
from backend.app.features.training import PublicationCatalog, freeze_training
from backend.app.ingest.contracts import InputError, json_text
from backend.app.p3 import jobs, read
from backend.app.p3.__main__ import submit_daily
from backend.app.p3.agent import FakeProvider
from backend.app.p3.feeds import Feed, FeedRunner, ingest_payload
from backend.app.p3.live_import import LeagueMap, LiveImporter, source_match
from backend.app.p3.predictor import PredictionRequest, run_models
from backend.app.p3.sources import store
from backend.app.p3.worker import AgentWorker, TrustedWorker, lottery_identity

PERMISSION = "synthetic fixture"


def record_audit(filename: str, body: object) -> None:
    directory = os.environ.get("FRA_P3_EVIDENCE_DIR")
    if directory:
        path = Path(directory)
        path.mkdir(parents=True, exist_ok=True)
        (path / filename).write_text(json_text(body) + "\n")


def cover_conflict(engine: Engine, match: dict[str, Any]) -> str:
    source = "contrast-" + uuid4().hex[:12]
    operator(engine, source, "FIXTURE")
    player = uuid4()
    stamp = datetime.now(UTC) - timedelta(minutes=2)
    factors = []
    cases: tuple[dict[str, Any], ...] = (
        {"factor": "INJURY", "value": "REPORTED_ABSENT", "player_id": player},
        {"factor": "LINEUP", "value": "EXPECTED_STARTER", "player_id": player},
        {"factor": "TACTICS", "value": "PRESSING"},
        {"factor": "TACTICS", "value": "LOW_BLOCK", "team_id": match["away_id"]},
    )
    for index, data in enumerate(cases):
        factors.append({
            "kind": "FACTOR", "source_event_id": f"claim-{index}", "match_id": match["id"],
            "team_id": match["home_id"], "event_at": stamp,
        } | data)
    with engine.begin() as conn:
        assert store(conn, NS, source, json_text(factors).encode()) == len(factors)
    return source


def listing(s: Scenario, kickoff: datetime, *, sale: str = "OPEN") -> dict[str, Any]:
    return {
        "kind": "LOTTERY", "product": "CN_SPORTS_LOTTERY_FOOTBALL",
        "business_date": kickoff.date(), "official_number": "周一901",
        "source_event_id": "test-r1-lottery", "league": "验收虚拟联赛",
        "competition": s.manifest.competition_key, "season": s.manifest.season_key,
        "home": "Alpha", "away": "Zeta", "kickoff": kickoff, "sale": sale, "status": "SCHEDULED",
    }


def test_p3_r1_global_fixture_full_lifecycle(
    api_settings: Settings, importer_engine: Engine, tmp_path: Path,
) -> None:
    pg_enabled()
    s, targets, kickoff = seed(importer_engine, tmp_path)
    fixture: dict[str, Any] = {
        "event_id": "external-only-77", "league_id": s.manifest.provider_competition,
        "season_id": s.manifest.provider_season, "home_id": "provider-a", "away_id": "provider-z",
        "home_name": "Alpha", "away_name": "Zeta", "kickoff": kickoff,
        "phase": "REGULAR_SEASON", "status": "SCHEDULED",
    }
    binding = LeagueMap.model_validate({
        "manifest": s.manifest.model_copy(update={"authorization_ref": PERMISSION}),
        "format": "DOUBLE_ROUND_ROBIN_REGULAR_SEASON",
        "teams": [{"provider_id": "provider-a", "team_key": "alpha"},
                  {"provider_id": "provider-z", "team_key": "zeta"}],
    })
    live = LiveImporter(importer_engine, s.store, (binding,))
    identifiers = (
        importer_engine, NS, s.manifest.source_key, fixture["league_id"], fixture["season_id"],
        fixture["event_id"],
    )
    assert source_match(*identifiers) is None

    with (
        worker_engine(api_settings, "p3_trusted") as trusted,
        worker_engine(api_settings, "agent") as agent,
        worker_engine(api_settings, "modeltest") as model,
    ):
        operator(trusted, s.manifest.source_key, "FIXTURE")
        lottery_source = "lifecycle-lottery-" + uuid4().hex[:10]
        operator(trusted, lottery_source, "LOTTERY")

        def load(row: dict[str, Any]) -> dict[str, Any]:
            packet = json_text({"schema_version": 1, "mode": "DELTA", "fixtures": [row]}).encode()
            return ingest_payload(trusted, NS, s.manifest.source_key, packet, "DELTA", live=live)

        created = load(fixture)
        match = source_match(*identifiers)
        assert isinstance(match, UUID)
        assert created["event_keys"] == [str(match)]
        assert created["imports"][0]["counts"]["created"] == 1
        history = s.data(fixture["event_id"])
        initial_schedule = history["schedule"][-1]
        assert initial_schedule["availability_basis"] == "FIRST_OBSERVED"
        assert initial_schedule["available_at"] == initial_schedule["observed_at"]
        repeated = load(fixture)
        assert repeated["imports"][0]["reused"]
        revised_kickoff = kickoff + timedelta(minutes=15)
        delayed = load(fixture | {"kickoff": revised_kickoff})
        assert delayed["imports"][0]["counts"]["revised"] == 1
        assert source_match(*identifiers) == match
        assert len(s.data(fixture["event_id"])["schedule"]) == 2
        rows = read.matches(importer_engine, NS, None, 100, 0, CONFIG.buffer_minutes)
        assert next(row for row in rows if row["id"] == match)["eligible"]
        combined = json_text([listing(s, revised_kickoff)]).encode()
        ingest_payload(trusted, NS, lottery_source, combined, "FULL", live=live)
        with trusted.connect() as conn:
            assert lottery_identity(conn, NS, match, datetime.now(UTC), revised_kickoff)

        job_id = jobs.create_job(trusted, CONFIG, request(match))
        trusted_worker = TrustedWorker(
            trusted, importer_engine, CONFIG, lambda req: run_models(model, req),
        )
        assert trusted_worker.process()
        case = jobs.detail(trusted, CONFIG, job_id)["items"][0]
        assert case["state"] == "READY", case
        assert AgentWorker(agent, CONFIG).process() and trusted_worker.process()
        frozen = read.report(trusted, NS, case["id"])
        assert frozen["body"]["lottery"][0]["official_number"] == "周一901"
        assert "goals_home" not in json_text(frozen["body"]["evidence"])
        assert frozen["body"]["status"] == "EVIDENCE_INSUFFICIENT"

        # Explicit TEST correction moves the kickoff into the past. No simulated clock
        # enters the freeze path. The official completion is still first seen now.
        earlier = (datetime.now(UTC) - timedelta(hours=3)).replace(second=0, microsecond=0)
        before = datetime.now(UTC)
        finished = load(fixture | {
            "kickoff": earlier, "status": "FINISHED", "regulation_score": [3, 2],
            "finished_at": earlier + timedelta(minutes=100),
        })
        assert not finished["quarantined"], finished
        result = s.data(fixture["event_id"])["results"][-1]
        assert result["goals_home"] == 3 and result["goals_away"] == 2
        assert result["available_at"] >= before and result["available_at"] == result["observed_at"]

        snapshots = []
        for as_of in (before, datetime.now(UTC)):
            snapshots.append(freeze_training(
                importer_engine, PitQuery(target_match_id=targets[1], cutoff=as_of,
                                          mode="LIVE", namespace=NS),
                s.manifest.competition_key, PublicationCatalog.load(CONFIG.receipts),
            ))
        assert match not in {obs.match_id for obs in snapshots[0].envelope.features.observations}
        assert match in {obs.match_id for obs in snapshots[1].envelope.features.observations}
        assert read.report(trusted, NS, case["id"])["sha256"] == frozen["sha256"]

        reverse = fixture | {
            "event_id": "cancelled-77", "home_id": fixture["away_id"],
            "away_id": fixture["home_id"], "home_name": "Zeta", "away_name": "Alpha",
        }
        assert load(reverse)["imports"][0]["counts"]["created"] == 1
        assert load(reverse | {"status": "CANCELLED"})["imports"][0]["counts"]["revised"] == 1
        cancelled = s.data("cancelled-77")
        assert cancelled["schedule"][-1]["status"] == "CANCELLED"
        assert cancelled["results"][-1]["goals_home"] is None

        cup = load(fixture | {"event_id": "cup-77", "phase": "CUP_KNOCKOUT"})
        assert cup["quarantined"] == [
            {"id": "cup-77", "reason": "P3_LIVE_SCOPE_OR_TIME_UNVERIFIED"},
        ]
        record_audit("fixture-lifecycle.json", {
            "namespace": "TEST", "source_event_id": fixture["event_id"], "internal_match_id": match,
            "schedule_initial": initial_schedule, "schedule_revised_at": delayed["observed_at"],
            "repeated_reused": repeated["imports"][0]["reused"], "report_sha256": frozen["sha256"],
            "report_cutoff": frozen["cutoff"], "report_item": case["id"], "result": result,
            "other_training_before": snapshots[0].feature_sha256,
            "other_training_after": snapshots[1].feature_sha256,
            "before_includes_result": False, "after_includes_result": True, "cup_quarantine": True,
            "cancelled_match_id": cancelled["id"], "cancelled_status": "CANCELLED",
        })
        with trusted.begin() as conn:
            conn.execute(text("UPDATE fra.p3_sources SET enabled=false WHERE source=:src"),
                         {"src": lottery_source})


def test_p3_r1_exact_ambiguity_is_persisted(
    api_settings: Settings, importer_engine: Engine, tmp_path: Path,
) -> None:
    pg_enabled()
    s, _, kickoff = seed(importer_engine, tmp_path)
    other = Scenario(importer_engine, tmp_path, "ambiguous-" + uuid4().hex[:10])
    reusable = s.manifest.model_dump()
    reusable["source_key"] = other.manifest.source_key
    reusable["uri"] = other.manifest.uri
    reusable["aliases"] = [
        alias.model_copy(update={"team_key": "alternate-alpha"}) if alias.team_key == "alpha"
        else alias for alias in s.manifest.aliases
    ]
    other.manifest = s.manifest.model_validate(reusable)
    spec = {
        "Date": kickoff.date().isoformat(), "Time": kickoff.strftime("%H:%M"),
        "ScheduleAvailableAt": (datetime.now(UTC) - timedelta(hours=3)).isoformat(),
    }
    s.ingest(fixture_row("first", "Alpha", "Zeta", **spec), observed=datetime.now(UTC))
    other.ingest(fixture_row("second", "Alpha", "Zeta", **spec), observed=datetime.now(UTC))
    first, second = s.data("first")["id"], other.data("second")["id"]
    assert first != second
    with worker_engine(api_settings, "p3_trusted") as trusted:
        source = "lottery-ambiguity-" + uuid4().hex[:10]
        operator(trusted, source, "LOTTERY")
        with trusted.begin() as conn, importer_engine.connect() as history:
            assert store(conn, NS, source, json_text([listing(s, kickoff)]).encode(),
                         history=history) == 1
            resolution = one(conn, """
                SELECT state,candidates,match_id FROM fra.p3_links WHERE source=:src
            """, src=source)
            assert resolution and resolution["state"] == "AMBIGUOUS" and not resolution["match_id"]
            assert set(resolution["candidates"]) == {str(first), str(second)}
        record_audit("ambiguity.json", {"namespace": "TEST", **resolution})
        with trusted.begin() as conn:
            conn.execute(text("UPDATE fra.p3_sources SET enabled=false WHERE source=:src"),
                         {"src": source})


def test_p3_r1_full_delta_and_independent_feed_health(
    api_settings: Settings, importer_engine: Engine, tmp_path: Path,
) -> None:
    pg_enabled()
    s, targets, kickoff = seed(importer_engine, tmp_path)
    base = listing(s, kickoff) | {"away": "Beta"}
    with worker_engine(api_settings, "p3_trusted") as trusted:
        left = "health-one-" + uuid4().hex[:8]
        right = "health-two-" + uuid4().hex[:8]
        live = LiveImporter(importer_engine, s.store, ())
        for source in (left, right):
            operator(trusted, source, "LOTTERY")
        f1 = Feed(key=left, mode="FULL", url="https://source.example.org/lottery",
                  host="source.example.org", interval=60, freshness=120, daily_requests=2)
        f2 = f1.model_copy(update={"key": right, "url": "https://other.example.org/lottery",
                                   "host": "other.example.org", "daily_requests": 1})
        offline = set()

        def network(url: str, host: str, token: str | None, **_: Any) -> bytes:
            if host in offline:
                raise httpx.ConnectError("fixture failure")
            return json_text({"mode": "FULL", "records": [base]}).encode()

        runner = FeedRunner(trusted, NS, live, network)
        assert runner.refresh(f1, probe=True)["observations"] == 1
        assert runner.refresh(f2, probe=True)["observations"] == 1
        with pytest.raises(InputError, match="P3_SOURCE_BUDGET_LIMIT"):
            runner.refresh(f2)
        with pytest.raises(InputError, match="P3_SOURCE_RATE_LIMIT"):
            runner.refresh(f1)
        with trusted.connect() as conn:
            assert len(lottery_identity(conn, NS, targets[0], datetime.now(UTC), kickoff)) == 2
        offline.add(f1.host)
        with trusted.begin() as conn:
            conn.execute(text("""
                UPDATE fra.p3_source_attempts SET started_at=started_at-interval '65 seconds'
                WHERE source=:src
            """), {"src": left})
        with pytest.raises(InputError, match="P3_SOURCE_UNAVAILABLE"):
            runner.refresh(f1)
        with trusted.connect() as conn:
            current = lottery_identity(conn, NS, targets[0], datetime.now(UTC), kickoff)
            assert [row["source"] for row in current] == [right]
            stale = lottery_identity(conn, NS, targets[0], datetime.now(UTC) + timedelta(minutes=3),
                                     kickoff)
            assert stale == []
        queued = jobs.create_job(trusted, CONFIG, request(
            targets[0], key="daily-stale-before-freeze",
        ))
        ingest_payload(trusted, NS, right, b'{"mode":"FULL","records":[]}', "FULL", live=live)
        def cannot_predict(_: Any) -> dict[str, Any]:
            raise AssertionError("stale lottery must stop before prediction")

        assert TrustedWorker(trusted, importer_engine, CONFIG, cannot_predict).process()
        blocked = jobs.detail(trusted, CONFIG, queued)
        assert blocked["items"][0]["error_code"] == "P3_LOTTERY_SOURCE_STALE"
        assert blocked["state"] == "BLOCKED"
        ingest_payload(trusted, NS, right, b'{"mode":"DELTA","records":[]}', "DELTA", live=live)
        with pytest.raises(InputError, match="P3_NO_ELIGIBLE_LOTTERY"):
            submit_daily(trusted, CONFIG)
        with pytest.raises(InputError, match="P3_SOURCE_SNAPSHOT_STALE"):
            ingest_payload(trusted, NS, right, json_text({
                "mode": "FULL", "generated_at": datetime.now(UTC) - timedelta(hours=1),
                "records": [base],
            }).encode(), "FULL", live=live)
        ingest_payload(trusted, NS, right, json_text({
            "mode": "DELTA", "records": [base | {"sale": "UNKNOWN"}],
        }).encode(), "DELTA", live=live)
        with pytest.raises(InputError, match="P3_NO_ELIGIBLE_LOTTERY"):
            submit_daily(trusted, CONFIG)
        with trusted.begin() as conn:
            conn.execute(text("UPDATE fra.p3_sources SET enabled=false WHERE source=ANY(:src)"),
                         {"src": [left, right]})


def test_p3_r1_empty_model_replies_cannot_count_as_complete(
    api_settings: Settings, importer_engine: Engine, tmp_path: Path,
) -> None:
    pg_enabled()
    _, ids, _ = seed(importer_engine, tmp_path)

    class EmptyProvider(FakeProvider):
        def complete(self, prompt: str) -> tuple[str, int, int]:
            return '{"analyses":[]}', 0, 0

    with (
        worker_engine(api_settings, "p3_trusted") as trusted,
        worker_engine(api_settings, "agent") as agent,
        worker_engine(api_settings, "modeltest") as model,
    ):
        job = jobs.create_job(trusted, CONFIG, request(ids[0]))
        research = TrustedWorker(
            trusted, importer_engine, CONFIG, lambda req: run_models(model, req),
        )
        assert research.process()
        assert AgentWorker(agent, CONFIG, lambda _: EmptyProvider()).process()
        assert research.process()
        item = jobs.detail(trusted, CONFIG, job)["items"][0]
        frozen = read.report(trusted, NS, item["id"])["body"]
        assert frozen["status"] == "EVIDENCE_INSUFFICIENT"
        assert all(claim["kind"] == "UNKNOWN" for claim in frozen["claims"])



def test_p3_quality_freezes_partial_claims_and_keeps_same_snapshot_probabilities(
    api_settings: Settings, importer_engine: Engine, tmp_path: Path,
) -> None:
    pg_enabled()
    scenario, ids, _ = seed(importer_engine, tmp_path)

    class PartialProvider(FakeProvider):
        def complete(self, prompt: str) -> tuple[str, int, int]:
            payload = json.loads(prompt)
            if payload["task"] != "SYNTHESIS":
                return '{"analyses":[{"kind":"INFERENCE","mechanism":"bad"}]}', 5, 3
            options = payload["eligible_combinations"]["STYLE_CONTRAST"]
            assert options and all(row["quality"] == "STRUCTURE_INVALID"
                                   for row in payload["specialists"])
            valid = {
                "kind": "INFERENCE", "factor_key": "TACTICS", "mechanism": "STYLE_CONTRAST",
                "evidence_refs": [payload["evidence"][i - 1]["id"]
                                  for i in options[0]["support_rows"]],
                "direction": "NEUTRAL", "confidence": "LOW",
            }
            return json_text({"analyses": [valid, valid | {"direction": "HOME"}]}), 5, 3

    with (
        worker_engine(api_settings, "p3_trusted") as trusted,
        worker_engine(api_settings, "agent") as agent,
        worker_engine(api_settings, "modeltest") as model,
    ):
        with importer_engine.connect() as conn:
            match = one(conn, "SELECT id,home_id,away_id FROM fra.matches WHERE id=:id", id=ids[0])
        assert match
        cover_conflict(trusted, dict(match))
        job = jobs.create_job(trusted, CONFIG, request(ids[0]))
        research = TrustedWorker(
            trusted, importer_engine, CONFIG, lambda req: run_models(model, req),
        )
        assert research.process()
        assert AgentWorker(agent, CONFIG, lambda _: PartialProvider()).process()
        assert research.process()
        item = jobs.detail(trusted, CONFIG, job)["items"][0]
        report = read.report(trusted, NS, item["id"])
        body = report["body"]
        assert body["status"] == "PARTIALLY_COMPLETE"
        assert body["schema_version"] == "p3-agent-claims-v2"
        assert body["node_audit"]["TACTICS"]["quality"] == "STRUCTURE_INVALID"
        audit = body["node_audit"]["SYNTHESIS"]
        assert audit["quality"] == "PARTIALLY_VALIDATED"
        assert audit["diagnostics"][0]["reason"] == "DIRECTION_MISMATCH"
        synthesis, = [claim for claim in body["claims"] if claim["node"] == "SYNTHESIS"]
        assert synthesis["mechanism"] == "STYLE_CONTRAST"
        assert synthesis["direction"] == "NEUTRAL"
        snapshot = freeze_training(
            importer_engine, PitQuery(target_match_id=ids[0], cutoff=report["cutoff"],
                                      mode="LIVE", namespace=NS),
            scenario.manifest.competition_key, PublicationCatalog.load(CONFIG.receipts),
        )
        baseline = run_models(model, PredictionRequest(code_commit=CONFIG.code_commit,
                                                        snapshot=snapshot.envelope))
        for family in ("B0", "B1", "B2"):
            published = body["predictions"][family]
            assert published["distribution_sha256"] == baseline[family]["distribution_sha256"]
            assert published["parameters_sha256"] == baseline[family]["parameters_sha256"]
