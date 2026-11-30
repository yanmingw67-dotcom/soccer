"""Bridge approved external identities to the existing immutable P1 importer."""

import csv
import io
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, Field, model_validator
from sqlalchemy import Engine

from backend.app.db.history import one
from backend.app.ingest.contracts import (
    Contract,
    InputError,
    Key,
    Manifest,
    Namespace,
    Status,
    Text,
    digest,
    normalized,
)
from backend.app.ingest.service import import_csv
from backend.app.ingest.storage import RawStore


class ExternalFixture(Contract):
    event_id: Annotated[str, Field(pattern=r"^[a-zA-Z0-9_.-]{1,110}$")]
    league_id: Text
    season_id: Text
    home_id: Text
    away_id: Text
    home_name: Text
    away_name: Text
    kickoff: AwareDatetime
    status: Literal["SCHEDULED", "POSTPONED", "CANCELLED", "FINISHED"]
    phase: str = Field(max_length=40)
    finished_at: AwareDatetime | None = None
    regulation_score: tuple[
        Annotated[int, Field(strict=True, ge=0, le=99)],
        Annotated[int, Field(strict=True, ge=0, le=99)],
    ] | None = None

    @model_validator(mode="after")
    def clocks(self) -> "ExternalFixture":
        if self.kickoff.second or self.kickoff.microsecond:
            raise ValueError("kickoff requires minute precision")
        if self.home_id == self.away_id:
            raise ValueError("duplicate team")
        if self.status == "FINISHED":
            if not self.regulation_score or self.finished_at is None:
                raise ValueError("verified regulation scores and finish time required")
            if self.finished_at < self.kickoff + timedelta(minutes=90):
                raise ValueError("invalid finish chronology")
        elif self.regulation_score is not None or self.finished_at is not None:
            raise ValueError("score requires verified finished status")
        return self


class FixtureBatch(Contract):
    schema_version: Literal[1]
    mode: Literal["FULL", "DELTA"]
    generated_at: AwareDatetime | None = None
    fixtures: tuple[ExternalFixture, ...] = Field(max_length=1000)


class TeamMap(Contract):
    provider_id: Text
    team_key: Key


class LeagueMap(Contract):
    manifest: Manifest
    teams: tuple[TeamMap, ...] = Field(min_length=2, max_length=1000)
    # Approval establishes a double round robin regular season even with stable provider IDs.
    format: Literal["DOUBLE_ROUND_ROBIN_REGULAR_SEASON"]

    @model_validator(mode="after")
    def reviewed(self) -> "LeagueMap":
        m = self.manifest
        if (m.adapter != "mapped-csv" or m.identity != "PROVIDER_ID"
                or m.conservative_approval or not m.expected_matches
                or len({team.provider_id for team in self.teams}) != len(self.teams)
                or len({team.team_key for team in self.teams}) != len(self.teams)):
            raise ValueError("reviewed regular-season identity required")
        return self


class LiveImporter:
    def __init__(self, engine: Engine, raw: RawStore, mappings: tuple[LeagueMap, ...]) -> None:
        self.engine, self.raw = engine, raw
        self.mappings = mappings

    def admits_scope(
        self, ns: Namespace, source: str, permission: str, league: str, season: str,
    ) -> bool:
        return any(
            m.manifest.dataset_kind == ns and m.manifest.source_key == source
            and m.manifest.authorization_ref == permission
            and m.manifest.provider_competition == league and m.manifest.provider_season == season
            for m in self.mappings
        )

    def load(
        self, ns: Namespace, source: str, permission: str, raw: bytes, *,
        upstream: bytes | None = None,
    ) -> dict[str, Any]:
        native_capture = upstream is not None
        upstream = raw if upstream is None else upstream
        packet = FixtureBatch.model_validate_json(raw)
        mappings = {
            (m.manifest.provider_competition, m.manifest.provider_season): m for m in self.mappings
            if m.manifest.dataset_kind == ns and m.manifest.source_key == source
            and m.manifest.authorization_ref == permission
        }
        accepted = []
        confirmed: set[UUID] = set()
        rejected = []
        seen: set[tuple[str, str, str]] = set()
        # Capture time at the receiving process, independent of the source payload.
        observed = datetime.now(UTC)
        for row in packet.fixtures:
            key = (row.league_id, row.season_id, row.event_id)
            if key in seen:
                raise InputError("P3_LIVE_DUPLICATE_EXTERNAL_ID")
            seen.add(key)
        grouped: dict[tuple[str, str], list[ExternalFixture]] = {}
        for row in packet.fixtures:
            scope = (row.league_id, row.season_id)
            if (row.phase != "REGULAR_SEASON" or scope not in mappings
                    or row.finished_at is not None and row.finished_at > observed):
                rejected.append({"id": row.event_id, "reason": "P3_LIVE_SCOPE_OR_TIME_UNVERIFIED"})
                continue
            grouped.setdefault(scope, []).append(row)
        for scope, fixtures in grouped.items():
            binding = mappings[scope]
            output = io.StringIO(newline="")
            fields = binding.manifest.fields
            header = [name for name in fields.model_dump().values() if name]
            writer = csv.DictWriter(output, header)
            writer.writeheader()
            team_map = {team.provider_id: team.team_key for team in binding.teams}
            staged = []
            for row in fixtures:
                local = row.kickoff.astimezone(ZoneInfo(binding.manifest.source_timezone))
                pairs = ((row.home_id, row.home_name), (row.away_id, row.away_name))
                if any(not any(
                    alias.team_key == team_map.get(team)
                    and normalized(alias.alias) == normalized(name)
                    and alias.valid_from <= local.date() <= alias.valid_to
                    for alias in binding.manifest.aliases
                ) for team, name in pairs):
                    rejected.append({"id": row.event_id, "reason": "P3_LIVE_TEAM_UNMAPPED"})
                    continue
                home, away = row.regulation_score or ("", "")
                result = ""
                if row.regulation_score:
                    first, second = row.regulation_score
                    result = "H" if first > second else "A" if second > first else "D"
                finished_at = row.finished_at
                if native_capture and finished_at is not None:
                    # Keep the first trustworthy finish bound for this source/kickoff.
                    # The official result's availability remains this import's observation.
                    prior = self.first_finish(ns, source, row)
                    if prior is not None:
                        finished_at = prior
                values = {
                    fields.division: row.league_id, fields.date: local.date().isoformat(),
                    fields.time: local.strftime("%H:%M"), fields.home: row.home_name,
                    fields.away: row.away_name, fields.match_id: row.event_id,
                    fields.status: Status(row.status), fields.goals_home: home,
                    fields.goals_away: away, fields.result: result,
                    fields.result_event: finished_at.isoformat() if finished_at else "",
                    fields.revision_evidence: binding.manifest.uri,
                }
                writer.writerow({key: value for key, value in values.items() if key is not None})
                staged.append(row)
            if not staged:
                continue
            csv_body = output.getvalue().encode()
            manifest = binding.manifest.model_copy(update={
                "csv_sha256": digest(csv_body), "upstream_sha256": digest(upstream),
                "upstream_uri": binding.manifest.uri,
                "encoding": "utf-8", "date_format": "%Y-%m-%d", "time_precision": "MINUTE",
                "status_semantics": "EXPLICIT",
            })
            report = import_csv(self.engine, self.raw, manifest, csv_body, observed,
                                upstream=upstream, verified_live=True)
            accepted.append(report)
            if not report.get("counts", {}).get("rejected"):
                for row in staged:
                    match = source_match(self.engine, ns, source, *scope, row.event_id)
                    if match:
                        confirmed.add(match)
        return {"imports": accepted, "quarantined": rejected, "observed_at": observed,
                "event_keys": sorted(map(str, confirmed))}

    def first_finish(
        self, ns: Namespace, source: str, fixture: ExternalFixture,
    ) -> datetime | None:
        match = source_match(
            self.engine, ns, source, fixture.league_id, fixture.season_id, fixture.event_id,
        )
        if not match:
            return None
        with self.engine.connect() as conn:
            first = one(conn, """
                SELECT min(r.event_at) AS first_finish FROM fra.match_results r
                JOIN fra.raw_records raw ON (raw.namespace,raw.id)=(r.namespace,r.raw_id)
                JOIN fra.import_batches b ON (b.namespace,b.id)=(raw.namespace,raw.batch_id)
                JOIN fra.raw_artifacts a ON (a.namespace,a.id)=(b.namespace,b.artifact_id)
                JOIN fra.data_sources s ON (s.namespace,s.id)=(a.namespace,a.source_id)
                WHERE r.namespace=:ns AND r.match_id=:match AND r.status='FINISHED'
                  AND s.source_key=:source AND r.kickoff_utc=:kickoff
                  AND r.event_at BETWEEN :minimum AND :observed
            """, ns=ns, match=match, source=source, kickoff=fixture.kickoff,
                minimum=fixture.kickoff + timedelta(minutes=90), observed=fixture.finished_at)
        bound = first["first_finish"] if first else None
        return bound if isinstance(bound, datetime) else None


def source_match(
    engine: Engine, ns: Namespace, source: str, league: str, season: str, event: str,
) -> UUID | None:
    with engine.connect() as conn:
        row = one(conn, """
            SELECT l.match_id FROM fra.match_source_links l
            JOIN fra.data_sources s ON (s.namespace,s.id)=(l.namespace,l.source_id)
            JOIN fra.source_seasons ss ON (ss.namespace,ss.source_id)=(s.namespace,s.id)
            WHERE l.namespace=:ns AND s.source_key=:source
              AND ss.provider_competition=:league AND ss.provider_season=:season
              AND l.source_match_key=CONCAT(ss.season_id, ':', CAST(:event AS text))
        """, ns=ns, source=source, league=league, season=season, event=event)
    return UUID(str(row["match_id"])) if row else None
