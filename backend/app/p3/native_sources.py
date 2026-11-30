"""Approved supplier requests and normalization for the trusted P3 worker."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, TypeAdapter, model_validator

from backend.app.ingest.contracts import Contract, InputError, Key, Text, json_text
from backend.app.p3.live_import import ExternalFixture, FixtureBatch
from backend.app.p3.sources import FactorObservation

Provider = Literal["football-data-v4", "api-football-v3"]
Resource = Literal["fixtures", "standings", "lineups", "injuries"]
PositiveId = Annotated[int, Field(strict=True, gt=0, lt=10**12)]
ProviderKey = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,11}$")]
Timestamp = TypeAdapter(AwareDatetime)
ROUTES = {
    "football-data-v4": ("api.football-data.org", "X-Auth-Token"),
    "api-football-v3": ("v3.football.api-sports.io", "x-apisports-key"),
}


class FactorTarget(Contract):
    fixture: PositiveId
    match: UUID
    kickoff: AwareDatetime
    home: PositiveId
    away: PositiveId
    home_id: UUID
    away_id: UUID
    players: dict[ProviderKey, UUID] = Field(default_factory=dict, max_length=100)

    @model_validator(mode="after")
    def distinct(self) -> "FactorTarget":
        if (self.home == self.away or self.home_id == self.away_id
                or len(set(self.players.values())) != len(self.players)):
            raise ValueError("factor identity mapping is ambiguous")
        return self


class NativeFeed(Contract):
    provider: Provider
    resource: Resource
    approval_ref: Text
    league: PositiveId
    season: Annotated[int, Field(strict=True, ge=1900, le=2199)]
    season_id: PositiveId | None = None
    competition_key: Key | None = None
    season_key: Key | None = None
    lookback_days: int = Field(default=3, ge=1, le=14)
    ahead_days: int = Field(default=10, ge=1, le=21)
    targets: tuple[FactorTarget, ...] = Field(default=(), max_length=30)

    @model_validator(mode="after")
    def scope(self) -> "NativeFeed":
        if self.provider == "football-data-v4":
            if not self.season_id or self.resource not in {"fixtures", "standings"}:
                raise ValueError("Football-Data requires a reviewed season ID")
        elif self.season_id is not None:
            raise ValueError("API-Football season identity is its season year")
        if self.resource != "fixtures" and (not self.competition_key or not self.season_key):
            raise ValueError("factor feed requires a reviewed FRA competition and season")
        if (self.resource == "fixtures" and self.targets
                or self.resource == "standings" and not self.targets
                or self.resource in {"lineups", "injuries"} and len(self.targets) != 1
                or len({t.fixture for t in self.targets}) != len(self.targets)
                or len({t.match for t in self.targets}) != len(self.targets)):
            raise ValueError("invalid factor scope")
        return self

    def request(self, now: datetime) -> tuple[str, str, dict[str, str]]:
        host, _ = ROUTES[self.provider]
        day = now.astimezone(UTC).date()
        start = (day - timedelta(days=self.lookback_days)).isoformat()
        end = (day + timedelta(days=self.ahead_days)).isoformat()
        season = str(self.season)
        if self.provider == "football-data-v4":
            resource = "matches" if self.resource == "fixtures" else "standings"
            params = {"season": season}
            if self.resource == "fixtures":
                params.update(dateFrom=start, dateTo=end)
            return f"https://{host}/v4/competitions/{self.league}/{resource}", host, params
        if self.resource in {"lineups", "injuries"}:
            path, key = ("fixtures/lineups", "fixture") if self.resource == "lineups" else (
                "injuries", "fixture",
            )
            return f"https://{host}/{path}", host, {key: str(self.targets[0].fixture)}
        params = {"league": str(self.league), "season": season}
        if self.resource == "fixtures":
            params.update({"from": start, "to": end, "timezone": "UTC"})
        return f"https://{host}/{self.resource}", host, params


@dataclass(frozen=True)
class NativeBatch:
    normalized: bytes
    issues: list[dict[str, str]]


def positive_id(value: Any) -> int:
    if type(value) is not int or not 0 < value < 10**12:
        raise ValueError("invalid provider identity")
    return value


def checked_time(value: Any) -> datetime:
    # AwareDatetime also accepts numeric epochs. These fields are documented as ISO strings.
    if not isinstance(value, str):
        raise ValueError("missing provider time")
    return Timestamp.validate_python(value)


def object_at(row: Any, key: str) -> dict[str, Any]:
    value = row[key]
    if not isinstance(value, dict):
        raise ValueError("provider object required")
    return value


def array_at(row: Any, key: str, limit: int = 1000) -> list[Any]:
    value = row[key]
    if not isinstance(value, list) or len(value) > limit:
        raise ValueError("provider array required")
    return value


def native_rows(feed: NativeFeed, body: dict[str, Any]) -> list[Any]:
    if feed.provider == "football-data-v4":
        data = array_at(body, "matches" if feed.resource == "fixtures" else "standings")
        if feed.resource == "fixtures":
            count = object_at(body, "resultSet")["count"]
            if type(count) is not int or count != len(data):
                raise InputError("P3_NATIVE_RESULT_COUNT_MISMATCH")
        return data
    if body["errors"] not in ([], {}):
        raise InputError("P3_NATIVE_UPSTREAM_ERRORS")
    paging = object_at(body, "paging")
    if (type(paging["current"]) is not int or paging["current"] != 1
            or type(paging["total"]) is not int or paging["total"] not in {0, 1}):
        raise InputError("P3_NATIVE_PAGINATION_INCOMPLETE")
    data = array_at(body, "response")
    if type(body["results"]) is not int or body["results"] != len(data):
        raise InputError("P3_NATIVE_RESULT_COUNT_MISMATCH")
    params = body["parameters"]
    # Echo fields identify the record scope when individual lineup rows lack fixture IDs.
    expected = ({"fixture": feed.targets[0].fixture} if feed.resource in {"lineups", "injuries"}
                else {"league": feed.league, "season": feed.season})
    if not isinstance(params, dict) or any(
        str(params.get(key)) != str(value) for key, value in expected.items()
    ):
        raise InputError("P3_NATIVE_SCOPE_MISMATCH")
    expected_endpoint = "fixtures/lineups" if feed.resource == "lineups" else feed.resource
    if body.get("get") != expected_endpoint:
        raise InputError("P3_NATIVE_SCOPE_MISMATCH")
    return data


def fixture_from(
    feed: NativeFeed, body: dict[str, Any], row: dict[str, Any], observed: datetime,
) -> ExternalFixture:
    if feed.provider == "football-data-v4":
        competition = row.get("competition", body.get("competition"))
        if not isinstance(competition, dict) or competition.get("type") != "LEAGUE":
            raise InputError("P3_NATIVE_PHASE_UNVERIFIED")
        league = positive_id(competition["id"])
        season = positive_id(row["season"]["id"])
        identity, stamp, native_status = row["id"], row["utcDate"], row["status"]
        phase = row.get("stage")
        home, away = row["homeTeam"], row["awayTeam"]
        status = {
            "TIMED": "SCHEDULED", "FINISHED": "FINISHED",
            "POSTPONED": "POSTPONED", "CANCELLED": "CANCELLED",
        }.get(native_status)
        if status == "FINISHED" and row["score"]["duration"] != "REGULAR":
            raise InputError("P3_NATIVE_REGULATION_UNVERIFIED")
        score = row["score"]["fullTime"] if status == "FINISHED" else None
    else:
        fixture, league_row = row["fixture"], row["league"]
        league = positive_id(league_row["id"])
        season = positive_id(league_row["season"])
        identity, stamp, native_status = fixture["id"], fixture["date"], fixture["status"]["short"]
        phase = "REGULAR_SEASON" if re.fullmatch(
            r"Regular Season - [1-9][0-9]{0,2}", str(league_row.get("round")),
        ) else None
        home, away = row["teams"]["home"], row["teams"]["away"]
        status = {
            "NS": "SCHEDULED", "FT": "FINISHED", "PST": "POSTPONED", "CANC": "CANCELLED",
        }.get(native_status)
        score = row["score"]["fulltime"] if status == "FINISHED" else None
    if league != feed.league or season != (feed.season_id or feed.season):
        raise InputError("P3_NATIVE_SCOPE_MISMATCH")
    if phase != "REGULAR_SEASON":
        raise InputError("P3_NATIVE_PHASE_UNVERIFIED")
    if status is None:
        # Live states are expected in a rolling collection. The existing pregame
        # buffer still applies. An in-play record ahead of its kickoff is unsafe.
        if native_status in {"IN_PLAY", "PAUSED", "1H", "HT", "2H", "ET", "BT", "P", "LIVE"}:
            if checked_time(stamp) > observed:
                raise InputError("P3_NATIVE_EARLY_START")
            raise InputError("P3_NATIVE_IN_PROGRESS")
        raise InputError("P3_NATIVE_STATUS_UNVERIFIED")
    kickoff = checked_time(stamp)
    if status == "SCHEDULED" and kickoff <= observed:
        raise InputError("P3_NATIVE_KICKOFF_ELAPSED")
    return ExternalFixture.model_validate(dict(
        event_id=str(positive_id(identity)), league_id=str(league), season_id=str(season),
        home_id=str(positive_id(home["id"])), away_id=str(positive_id(away["id"])),
        home_name=home["name"], away_name=away["name"], kickoff=kickoff, status=status,
        phase=phase, finished_at=observed if status == "FINISHED" else None,
        regulation_score=(score["home"], score["away"]) if score is not None else None,
    ))


def event_key(feed: NativeFeed, row: Any) -> str:
    try:
        return str(positive_id(row["id"] if feed.provider == "football-data-v4"
                               else row["fixture"]["id"]))
    except (KeyError, TypeError, ValueError):
        return "unknown"


def rankings(
    feed: NativeFeed, body: dict[str, Any], data: list[Any], observed: datetime,
    freshness: int,
) -> dict[int, tuple[int, datetime, datetime | None]]:
    if feed.provider == "football-data-v4":
        competition, season = body["competition"], body["season"]
        if (positive_id(competition["id"]) != feed.league or competition["type"] != "LEAGUE"
                or positive_id(season["id"]) != feed.season_id):
            raise InputError("P3_NATIVE_SCOPE_MISMATCH")
        tables = [item for item in data if item["type"] == "TOTAL"]
        if len(tables) != 1 or tables[0].get("stage") != "REGULAR_SEASON":
            raise InputError("P3_NATIVE_RANK_SCOPE_UNVERIFIED")
        table = array_at(tables[0], "table")
    else:
        if len(data) != 1:
            raise InputError("P3_NATIVE_RANK_SCOPE_UNVERIFIED")
        league = data[0]["league"]
        if (positive_id(league["id"]) != feed.league
                or positive_id(league["season"]) != feed.season):
            raise InputError("P3_NATIVE_SCOPE_MISMATCH")
        groups = array_at(league, "standings")
        if len(groups) != 1 or not isinstance(groups[0], list) or len(groups[0]) > 1000:
            raise InputError("P3_NATIVE_RANK_SCOPE_UNVERIFIED")
        table = groups[0]
    result: dict[int, tuple[int, datetime, datetime | None]] = {}
    for row in table:
        team = positive_id(row["team"]["id"])
        rank = positive_id(row["position" if feed.provider == "football-data-v4" else "rank"])
        if team in result or not 1 <= rank <= 100:
            raise InputError("P3_NATIVE_RANK_SCOPE_UNVERIFIED")
        source_time = checked_time(row["update"]) if row.get("update") is not None else None
        if source_time and not observed - timedelta(seconds=freshness) < source_time <= observed:
            raise InputError("P3_NATIVE_FACTOR_STALE")
        result[team] = rank, source_time or observed, source_time
    return result


def availability(
    feed: NativeFeed, data: list[Any], target: FactorTarget, observed: datetime,
    issues: list[dict[str, str]],
) -> list[FactorObservation]:
    records = []
    teams = {target.home: target.home_id, target.away: target.away_id}
    seen: set[tuple[int, int]] = set()
    lineup_teams: set[int] = set()
    for row in data:
        team = positive_id(row["team"]["id"])
        if team not in teams:
            raise InputError("P3_NATIVE_FACTOR_TEAM_MISMATCH")
        is_lineup = feed.resource == "lineups"
        if is_lineup:
            players = [entry["player"] for entry in array_at(row, "startXI", 11)]
            if team in lineup_teams:
                raise InputError("P3_NATIVE_DUPLICATE_IDENTITY")
            lineup_teams.add(team)
            if len(players) != 11:
                issues.append({"id": str(target.fixture), "reason": "P3_NATIVE_LINEUP_INCOMPLETE"})
                continue
        else:
            fixture, league = row["fixture"], row["league"]
            if (positive_id(fixture["id"]) != target.fixture
                    or checked_time(fixture["date"]) != target.kickoff
                    or positive_id(league["id"]) != feed.league
                    or positive_id(league["season"]) != feed.season):
                raise InputError("P3_NATIVE_SCOPE_MISMATCH")
            players = [row["player"]]
        for player in players:
            identifier = positive_id(player["id"])
            if (team, identifier) in seen:
                raise InputError("P3_NATIVE_DUPLICATE_IDENTITY")
            seen.add((team, identifier))
            if str(identifier) not in target.players:
                issues.append({"id": f"{target.fixture}:{identifier}",
                               "reason": "P3_NATIVE_PLAYER_UNMAPPED"})
                continue
            if not is_lineup and player.get("type") != "Missing Fixture":
                issues.append({"id": f"{target.fixture}:{identifier}",
                               "reason": "P3_NATIVE_ABSENCE_UNVERIFIED"})
                continue
            records.append(FactorObservation(
                kind="FACTOR", source_event_id=str(target.fixture), match_id=target.match,
                team_id=teams[team], player_id=target.players[str(identifier)],
                factor="LINEUP" if is_lineup else "INJURY", event_at=observed,
                value="CONFIRMED_STARTER" if is_lineup else "REPORTED_ABSENT",
            ))
    return records


def normalize_native(
    feed: NativeFeed, body: dict[str, Any], observed: datetime, freshness: int,
) -> NativeBatch:
    issues: list[dict[str, str]] = []
    try:
        data = native_rows(feed, body)
        if feed.resource == "fixtures":
            if not data:
                issues.append({"id": str(feed.league), "reason": "P3_NATIVE_EMPTY_RESPONSE"})
            fixtures = []
            seen = set()
            for row in data:
                key = event_key(feed, row)
                if key != "unknown" and key in seen:
                    raise InputError("P3_NATIVE_DUPLICATE_IDENTITY")
                seen.add(key)
                try:
                    fixtures.append(fixture_from(feed, body, row, observed))
                except InputError as error:
                    issues.append({"id": key, "reason": error.code})
                except (ValueError, KeyError, TypeError, AttributeError):
                    issues.append({"id": key, "reason": "P3_NATIVE_FIXTURE_INVALID"})
            batch = FixtureBatch(
                schema_version=1, mode="FULL", generated_at=observed, fixtures=tuple(fixtures),
            )
            return NativeBatch(batch.model_dump_json().encode(), issues)
        records: list[FactorObservation] = []
        ranks = rankings(feed, body, data, observed, freshness) if feed.resource == "standings" \
            else {}
        for target in feed.targets:
            if observed >= target.kickoff:
                issues.append({"id": str(target.fixture),
                               "reason": "P3_NATIVE_FACTOR_POST_KICKOFF"})
                continue
            if feed.resource == "standings":
                for provider_id, team in ((target.home, target.home_id),
                                          (target.away, target.away_id)):
                    if provider_id not in ranks:
                        issues.append({"id": f"{target.fixture}:{provider_id}",
                                       "reason": "P3_NATIVE_RANK_MISSING"})
                        continue
                    rank, event_at, published_at = ranks[provider_id]
                    records.append(FactorObservation(
                        kind="FACTOR", source_event_id=str(target.fixture), match_id=target.match,
                        team_id=team, factor="RANK", value=rank, unit="POSITION", event_at=event_at,
                        published_at=published_at,
                    ))
            else:
                records.extend(availability(feed, data, target, observed, issues))
        if not data:
            issues.append({"id": str(feed.league), "reason": "P3_NATIVE_EMPTY_RESPONSE"})
        return NativeBatch(json_text({
            "mode": "FULL", "generated_at": observed,
            "records": [row.model_dump(mode="json") for row in records],
        }).encode(), issues)
    except InputError:
        raise
    except (ValueError, KeyError, TypeError, AttributeError):
        raise InputError("P3_NATIVE_SCHEMA") from None
