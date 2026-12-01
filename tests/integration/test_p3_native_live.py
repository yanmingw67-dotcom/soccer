"""Synthetic supplier responses through real PostgreSQL roles and the P3 entry points."""

import json
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import Engine, text
from test_p1_history import importer_engine as importer_engine
from test_p2_research import worker_engine
from test_p3 import CONFIG, NS, operator, pg_enabled, request, seed

from backend.app.config.settings import Settings
from backend.app.db.history import one
from backend.app.ingest.contracts import InputError, json_text
from backend.app.p3 import jobs, read
from backend.app.p3.__main__ import submit_daily
from backend.app.p3.agent import FakeProvider
from backend.app.p3.feeds import Feed, FeedRunner
from backend.app.p3.live_import import LeagueMap, LiveImporter, source_match
from backend.app.p3.predictor import run_models
from backend.app.p3.worker import AgentWorker, TrustedWorker, check_training_egress, schedule

PERMISSION = "synthetic fixture"


def age_request(engine: Engine, key: str) -> None:
    # Fixture-only moving clock for quota tests, not the supplier capture time.
    with engine.begin() as conn:
        conn.execute(text("""
            UPDATE fra.p3_source_attempts SET started_at=started_at-interval '1 minute'
            WHERE namespace='TEST' AND source=:key
        """), {"key": key})


def native_feed(key: str, **native: Any) -> Feed:
    return Feed.model_validate({
        "key": key, "mode": "FULL", "interval": 30, "freshness": 900, "daily_requests": 6,
        "native": {"league": 900, "season": 2026, "approval_ref": PERMISSION} | native,
    })


def test_native_fixture_roundtrip_first_observation_and_shared_quota(
    api_settings: Settings, importer_engine: Engine, tmp_path: Path,
) -> None:
    pg_enabled()
    s, _, kickoff = seed(importer_engine, tmp_path)
    manifest = s.manifest.model_copy(update={
        "authorization_ref": PERMISSION, "provider_competition": "900", "provider_season": "901",
    })
    live = LiveImporter(importer_engine, s.store, (LeagueMap.model_validate({
        "manifest": manifest, "format": "DOUBLE_ROUND_ROBIN_REGULAR_SEASON",
        "teams": [{"provider_id": "10", "team_key": "alpha"},
                  {"provider_id": "20", "team_key": "zeta"}],
    }),))
    earlier = (datetime.now(UTC) - timedelta(hours=3)).replace(second=0, microsecond=0)
    row = {
        "id": 500, "status": "TIMED", "utcDate": kickoff, "stage": "REGULAR_SEASON",
        "season": {"id": 901}, "homeTeam": {"id": 10, "name": "Alpha"},
        "awayTeam": {"id": 20, "name": "Zeta"},
    }
    body: dict[str, Any] = {
        "competition": {"type": "LEAGUE", "id": 900}, "resultSet": {"count": 2},
        "matches": [row, row | {"id": 501, "stage": "FINAL"}],
    }
    http_requests: list[str] = []

    def http_stub(url: str, host: str, key: str, **options: Any) -> bytes:
        http_requests.append(url)
        assert host == "api.football-data.org" and url.endswith("/900/matches")
        assert key == "synthetic-test" and options["auth_header"] == "X-Auth-Token"
        return json_text(body).encode()

    config = CONFIG.model_copy(update={
        "football_data_key": SecretStr("synthetic-test"), "football_data_daily_requests": 3,
    })
    feed = native_feed(manifest.source_key, provider="football-data-v4", resource="fixtures",
                       season_id=901)
    with worker_engine(api_settings, "p3_trusted") as trusted:
        operator(trusted, feed.key, "FIXTURE")
        with pytest.raises(InputError, match="P3_SOURCE_UNAUTHORIZED"):
            FeedRunner(trusted, NS, live, config=config).refresh(feed, probe=True)
        runner = FeedRunner(trusted, NS, live, config=config, native_request=http_stub)
        assert feed.native is not None
        wrong_ref = feed.model_copy(update={
            "native": feed.native.model_copy(update={"approval_ref": "different approval"}),
        })
        with pytest.raises(InputError, match="P3_LIVE_IMPORTER_NOT_CONFIGURED"):
            runner.refresh(wrong_ref, probe=True)
        assert not http_requests

        receipt = runner.refresh(feed, probe=True)
        args = (importer_engine, NS, feed.key, "900", "901", "500")
        match_id = source_match(*args)
        assert match_id is not None and receipt["event_keys"] == [str(match_id)]
        assert receipt["native_issues"] == [{"id": "501", "reason": "P3_NATIVE_PHASE_UNVERIFIED"}]
        with trusted.begin() as conn:
            conn.execute(text("""
                UPDATE fra.p3_sources SET llm_allowed=false WHERE namespace='TEST' AND source=:key
            """), {"key": feed.key})
            with importer_engine.connect() as history:
                assert schedule(history, conn, NS, match_id)["kickoff_utc"] == kickoff
                with pytest.raises(InputError, match="P3_FIXTURE_EGRESS_NOT_AUTHORIZED"):
                    schedule(history, conn, NS, match_id, for_llm=True)
        first_digest = sha256(json_text(body).encode()).hexdigest()
        with trusted.connect() as conn:
            attempt = one(conn, """
                SELECT native_sha256,native_issues,error_code FROM fra.p3_source_attempts
                WHERE source=:source
            """, source=feed.key)
            assert attempt and attempt["native_sha256"] == first_digest
            assert attempt["native_issues"] == receipt["native_issues"]
        with pytest.raises(InputError, match="P3_SOURCE_RATE_LIMIT"):
            runner.refresh(feed)

        age_request(trusted, feed.key)
        body["matches"][0] = row | {
            "status": "FINISHED", "utcDate": earlier,
            "score": {"duration": "REGULAR", "fullTime": {"home": 2, "away": 1}},
        }
        before = datetime.now(UTC)
        runner.refresh(feed)
        first = s.data("500")["results"]
        assert len(first) == 1 and first[0]["event_at"] >= before
        assert first[0]["available_at"] == first[0]["observed_at"]
        with importer_engine.connect() as history, trusted.begin() as operational:
            with pytest.raises(InputError, match="P3_FIXTURE_EGRESS_NOT_AUTHORIZED"):
                check_training_egress(history, operational, NS, [first[0]["id"]])
            operational.execute(text("""
                UPDATE fra.p3_sources SET llm_allowed=true WHERE namespace='TEST' AND source=:key
            """), {"key": feed.key})
            check_training_egress(history, operational, NS, [first[0]["id"]])
        age_request(trusted, feed.key)
        runner.refresh(feed)
        assert s.data("500")["results"] == first
        other_key = "native-rank-" + uuid4().hex[:10]
        other = native_feed(other_key, provider="football-data-v4", resource="standings",
                            season_id=901, competition_key="test-league", season_key="test-p3",
                            targets=[{"fixture": 500, "match": match_id, "kickoff": kickoff,
                                      "home": 10, "away": 20, "home_id": uuid4(),
                                      "away_id": uuid4()}])
        operator(trusted, other.key, "FIXTURE")
        with pytest.raises(InputError, match="P3_SOURCE_BUDGET_LIMIT"):
            runner.refresh(other, probe=True)
        assert len(http_requests) == 3


class SyntheticRankModel(FakeProvider):
    def complete(self, prompt: str) -> tuple[str, int, int]:
        payload = json.loads(prompt)
        if payload["task"] != "TACTICS":
            return super().complete(prompt)
        ranks = [row for row in payload["evidence"] if row["factor"] == "RANK"]
        return json_text({"analyses": [{
            "kind": "INFERENCE", "factor_key": "RANK", "mechanism": "RANK_EDGE",
            "direction": "AWAY", "confidence": "LOW",
            "evidence_refs": [row["id"] for row in ranks],
        }]}), 0, 0


def test_native_factors_freeze_full_global_test_report_without_lottery(
    api_settings: Settings, importer_engine: Engine, tmp_path: Path,
) -> None:
    pg_enabled()
    scenario, ids, kickoff = seed(importer_engine, tmp_path)
    match = scenario.data("alpha-beta")
    with importer_engine.connect() as conn:
        target_ids = one(conn, "SELECT home_id,away_id FROM fra.matches WHERE id=:id", id=ids[0])
    assert target_ids
    fixture, home, away = 500, 10, 20
    league = {"id": 900, "season": 2026}
    target = {
        "fixture": fixture, "match": ids[0], "kickoff": kickoff, "home": home, "away": away,
        "home_id": target_ids["home_id"], "away_id": target_ids["away_id"],
        "players": {"1": UUID(int=100)},
    }
    scope = {
        "provider": "api-football-v3", "targets": [target],
        "competition_key": scenario.manifest.competition_key,
        "season_key": scenario.manifest.season_key,
    }
    injuries = native_feed("injuries-" + uuid4().hex[:10], resource="injuries", **scope)
    ranks = native_feed("ranks-" + uuid4().hex[:10], resource="standings", **scope)
    config = CONFIG.model_copy(update={
        "api_football_key": SecretStr("synthetic-test"), "api_football_daily_requests": 50,
    })

    def http_stub(url: str, host: str, token: str, **options: Any) -> bytes:
        assert host == "v3.football.api-sports.io"
        assert token == "synthetic-test" and options["auth_header"] == "x-apisports-key"
        endpoint = url.rsplit("/", 1)[-1]
        if endpoint == "injuries":
            response = [{
                "team": {"id": home}, "fixture": {"id": fixture, "date": kickoff}, "league": league,
                "player": {"id": 1, "type": "Missing Fixture", "reason": "TEST not sent"},
            }]
        else:
            response = [{"league": league | {"standings": [[
                {"team": {"id": home}, "rank": 13}, {"team": {"id": away}, "rank": 2},
            ]]}}]
        return json_text({
            "get": endpoint, "parameters": options["params"], "errors": [], "results": 1,
            "paging": {"current": 1, "total": 1}, "response": response,
        }).encode()

    with (
        worker_engine(api_settings, "p3_trusted") as trusted,
        worker_engine(api_settings, "agent") as agent,
        worker_engine(api_settings, "modeltest") as model,
    ):
        operator(trusted, injuries.key, "FIXTURE")
        operator(trusted, ranks.key, "FIXTURE")
        live = LiveImporter(importer_engine, scenario.store, ())
        feed_runner = FeedRunner(trusted, NS, live, config=config, native_request=http_stub)
        assert feed_runner.refresh(injuries, probe=True)["observations"] == 1
        age_request(trusted, injuries.key)
        assert feed_runner.refresh(ranks, probe=True)["observations"] == 2
        with pytest.raises(InputError, match="P3_NO_ELIGIBLE_LOTTERY"):
            submit_daily(trusted, config)

        job_id = jobs.create_job(trusted, config, request(match["id"], key="global-test"))
        worker = TrustedWorker(trusted, importer_engine, config, lambda req: run_models(model, req))
        assert worker.process()
        agent_worker = AgentWorker(agent, config, lambda _: SyntheticRankModel())
        assert agent_worker.process() and worker.process()
        item = jobs.detail(trusted, config, job_id)["items"][0]
        report = read.report(trusted, NS, item["id"])
        assert report["body"]["status"] == "COMPLETE", report["body"]["node_audit"]
        assert report["body"]["lottery"] == []
        mechanisms = {claim["mechanism"] for claim in report["body"]["claims"]
                      if claim["kind"] == "INFERENCE"}
        assert mechanisms >= {"FORM_EDGE", "RANK_EDGE", "AVAILABILITY_RISK"}
        assert set(report["body"]["predictions"]) == {"B0", "B1", "B2"}
        assert report["cutoff"] <= report["created_at"] < kickoff
        assert "TEST not sent" not in json_text(report)
