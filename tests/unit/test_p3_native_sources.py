"""Synthetic supplier-shaped payloads. Network I/O is replaced with HTTP MockTransport."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest

from backend.app.ingest.contracts import InputError
from backend.app.p3.live_import import FixtureBatch
from backend.app.p3.native_sources import NativeFeed, normalize_native
from backend.app.p3.sources import FixtureSourceAdapter, fetch

AT = datetime(2026, 11, 30, 10, tzinfo=UTC)
NEXT = AT + timedelta(hours=2)
PAST = AT - timedelta(hours=3)
MATCH = UUID(int=1)
HOME, AWAY, PLAYER = (UUID(int=index) for index in (2, 3, 4))


def config(
    provider: str, resource: str, *, kickoff: datetime = NEXT,
) -> NativeFeed:
    return NativeFeed.model_validate({
        "provider": provider, "resource": resource, "approval_ref": "synthetic test",
        "league": 900, "season": 2026,
        "season_id": 901 if provider == "football-data-v4" else None,
        "competition_key": "test-league", "season_key": "test-season",
        "targets": [] if resource == "fixtures" else [{
            "fixture": 500, "match": MATCH, "home": 10, "away": 20,
            "home_id": HOME, "away_id": AWAY, "kickoff": kickoff, "players": {"1": PLAYER},
        }],
    })


def fdo_fixture(
    status: str, fixture: int, kickoff: datetime, *, stage: str = "REGULAR_SEASON",
) -> dict[str, Any]:
    return {
        "id": fixture, "status": status, "utcDate": kickoff.isoformat(), "stage": stage,
        "season": {"id": 901}, "homeTeam": {"id": 10, "name": "Synthetic Home"},
        "awayTeam": {"id": 20, "name": "Synthetic Away"},
        "score": {"duration": "REGULAR", "fullTime": {"home": 2, "away": 1}},
    }


def apif_fixture(
    status: str, fixture: int, kickoff: datetime, *, round_name: str = "Regular Season - 1",
) -> dict[str, Any]:
    return {
        "fixture": {"id": fixture, "status": {"short": status}, "date": kickoff.isoformat()},
        "league": {"id": 900, "season": 2026, "round": round_name},
        "teams": {"home": {"id": 10, "name": "Synthetic Home"},
                  "away": {"id": 20, "name": "Synthetic Away"}},
        "score": {"fulltime": {"home": 2, "away": 1}},
    }


def envelope(endpoint: str, data: list[Any]) -> dict[str, Any]:
    return {
        "get": endpoint, "errors": [], "results": len(data),
        "paging": {"current": 1, "total": 1},
        "parameters": {"fixture": "500"} if endpoint in {"fixtures/lineups", "injuries"}
        else {"league": "900", "season": "2026"}, "response": data,
    }


@pytest.mark.parametrize(("vendor", "header", "host"), [
    ("football-data-v4", "X-Auth-Token", "api.football-data.org"),
    ("api-football-v3", "x-apisports-key", "v3.football.api-sports.io"),
])
def test_native_fixed_route_and_auth(
    monkeypatch: pytest.MonkeyPatch, vendor: str, header: str, host: str,
) -> None:
    setup = config(vendor, "fixtures")
    url, requested_host, params = setup.request(AT)
    assert requested_host == host
    assert params["season"] == "2026"

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET" and request.url.host == host
        assert request.headers[header] == "synthetic-key"
        assert "authorization" not in request.headers
        assert dict(request.url.params) == params
        return httpx.Response(302, headers={"Location": "https://redirect.invalid"})

    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **opts: client(
        transport=httpx.MockTransport(respond), **opts,
    ))
    with pytest.raises(httpx.HTTPStatusError) as err:
        fetch(url, host, "synthetic-key", auth_header=header, params=params)
    assert err.value.response.status_code == 302


@pytest.mark.parametrize("vendor", ["football-data-v4", "api-football-v3"])
def test_regular_fixtures_and_terminal_quarantine(vendor: str) -> None:
    setup = config(vendor, "fixtures")
    if vendor == "football-data-v4":
        rows = [fdo_fixture("TIMED", 1, NEXT), fdo_fixture("FINISHED", 2, PAST),
                fdo_fixture("SCHEDULED", 3, NEXT), fdo_fixture("TIMED", 4, NEXT, stage="FINAL"),
                fdo_fixture("FINISHED", 5, PAST) | {"score": {"duration": "EXTRA_TIME"}},
                fdo_fixture("TIMED", 6, NEXT) | {"season": {"id": 902}},
                fdo_fixture("IN_PLAY", 7, NEXT), fdo_fixture("CANCELLED", 8, NEXT)]
        body = {"competition": {"type": "LEAGUE", "id": 900},
                "resultSet": {"count": len(rows)}, "matches": rows}
    else:
        rows = [apif_fixture("NS", 1, NEXT), apif_fixture("FT", 2, PAST),
                apif_fixture("TBD", 3, NEXT), apif_fixture("NS", 4, NEXT, round_name="Final"),
                apif_fixture("AET", 5, PAST),
                apif_fixture("NS", 6, NEXT) | {"league": {"id": 902, "season": 2026}},
                apif_fixture("1H", 7, NEXT), apif_fixture("CANC", 8, NEXT)]
        body = envelope("fixtures", rows)
    batch = normalize_native(setup, body, AT, 900)
    packet = FixtureBatch.model_validate_json(batch.normalized)
    assert packet.mode == "FULL" and packet.generated_at == AT
    assert [row.event_id for row in packet.fixtures] == ["1", "2", "8"]
    assert packet.fixtures[1].regulation_score == (2, 1)
    assert packet.fixtures[1].finished_at == AT
    assert packet.fixtures[2].status == "CANCELLED"
    assert [issue["id"] for issue in batch.issues] == ["3", "4", "5", "6", "7"]


@pytest.mark.parametrize(("replacement", "error"), [
    ({"errors": {"requests": "synthetic quota error"}}, "P3_NATIVE_UPSTREAM_ERRORS"),
    ({"paging": {"current": 1, "total": 2}}, "P3_NATIVE_PAGINATION_INCOMPLETE"),
    ({"results": 2}, "P3_NATIVE_RESULT_COUNT_MISMATCH"),
    ({"parameters": {"fixture": "501"}}, "P3_NATIVE_SCOPE_MISMATCH"),
])
def test_api_football_invalid_envelope(replacement: dict[str, Any], error: str) -> None:
    body = envelope("injuries", [])
    with pytest.raises(InputError, match=error):
        normalize_native(config("api-football-v3", "injuries"), body | replacement, AT, 900)


@pytest.mark.parametrize("vendor", ["football-data-v4", "api-football-v3"])
def test_regular_standings_bind_both_teams(vendor: str) -> None:
    if vendor == "football-data-v4":
        table = [{"team": {"id": team}, "position": rank} for team, rank in ((10, 1), (20, 14))]
        body = {
            "competition": {"type": "LEAGUE", "id": 900}, "season": {"id": 901},
            "standings": [{"stage": "REGULAR_SEASON", "type": "TOTAL", "table": table}],
        }
    else:
        table = [{"team": {"id": team}, "rank": rank, "update": PAST.isoformat()}
                 for team, rank in ((10, 1), (20, 14))]
        body = envelope("standings", [{"league": {"id": 900, "season": 2026,
                                                  "standings": [table]}}])
    batch = normalize_native(config(vendor, "standings"), body, AT, 14400)
    raw_records = json.dumps(json.loads(batch.normalized)["records"]).encode()
    hits = FixtureSourceAdapter().parse(raw_records)
    assert [(row.kind, row.team_id, row.value) for row in hits if row.kind == "FACTOR"] == [
        ("FACTOR", HOME, 1), ("FACTOR", AWAY, 14),
    ]
    assert not batch.issues
    if vendor == "api-football-v3":
        with pytest.raises(InputError, match="P3_NATIVE_FACTOR_STALE"):
            normalize_native(config(vendor, "standings"), body, AT, 60)


def test_lineups_and_injuries_use_verified_pre_match_scope() -> None:
    xi = [{"player": {"id": index}} for index in range(1, 12)]
    lineup = envelope("fixtures/lineups", [{"team": {"id": 10}, "startXI": xi}])
    feed = config("api-football-v3", "lineups")
    batch = normalize_native(feed, lineup, AT, 900)
    records = json.loads(batch.normalized)["records"]
    assert len(records) == 1 and records[0]["value"] == "CONFIRMED_STARTER"
    assert records[0]["player_id"] == str(PLAYER) and len(batch.issues) == 10
    late = normalize_native(feed, lineup, NEXT, 900)
    assert not json.loads(late.normalized)["records"]
    assert late.issues[0]["reason"] == "P3_NATIVE_FACTOR_POST_KICKOFF"

    injury = {"team": {"id": 10}, "player": {"id": 1, "type": "Missing Fixture"},
              "fixture": {"id": 500, "date": NEXT.isoformat()},
              "league": {"id": 900, "season": 2026}}
    feed = config("api-football-v3", "injuries")
    batch = normalize_native(feed, envelope("injuries", [injury]), AT, 900)
    records = json.loads(batch.normalized)["records"]
    assert records[0]["value"] == "REPORTED_ABSENT"
    assert datetime.fromisoformat(records[0]["event_at"]) == AT
    batch = normalize_native(feed, envelope("injuries", [
        injury | {"player": {"id": 1, "type": "Questionable"}},
    ]), AT, 900)
    assert not json.loads(batch.normalized)["records"]
    assert batch.issues[0]["reason"] == "P3_NATIVE_ABSENCE_UNVERIFIED"
