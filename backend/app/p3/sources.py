"""Operator-only ingestion for licensed normalized feeds and append-only observations."""

import json
import unicodedata
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, UUID, uuid5

import httpx
from pydantic import AwareDatetime, Field, StringConstraints, TypeAdapter, model_validator
from sqlalchemy import Connection, text
from sqlalchemy.exc import IntegrityError

from backend.app.db.history import one, rows
from backend.app.ingest.contracts import (
    Contract,
    InputError,
    Key,
    Namespace,
    Text,
    json_hash,
    json_text,
)

MAX_BODY = 2 * 1024 * 1024
SourceKind = Literal["LOTTERY", "FIXTURE"]
FixtureStatus = Literal["SCHEDULED", "POSTPONED", "CANCELLED", "FINISHED", "UNKNOWN"]
Factor = Literal["LINEUP", "INJURY", "TACTICS", "RANK", "NEWS", "XG"]
EventKey = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9:_./-]{1,120}$")]


class LotteryFixture(Contract):
    kind: Literal["LOTTERY"]
    product: Literal["CN_SPORTS_LOTTERY_FOOTBALL"]
    business_date: date
    official_number: Text
    source_event_id: EventKey
    league: Text
    competition: Key | None = None
    season: Key | None = None
    stage: Key | None = None
    home: Text
    away: Text
    kickoff: AwareDatetime | None
    sale: Literal["OPEN", "CLOSED", "SUSPENDED", "CANCELLED", "UNKNOWN"]
    status: FixtureStatus
    sales_start: AwareDatetime | None = None
    sales_end: AwareDatetime | None = None

    @property
    def key(self) -> str:
        return identity(self.business_date, self.source_event_id)


def identity(day: date, source_event_id: str) -> str:
    return f"{day.isoformat()}:{source_event_id}"


class LotteryMarket(Contract):
    kind: Literal["MARKET"]
    business_date: date
    source_event_id: EventKey
    play: Literal["WDL", "HANDICAP_WDL", "CORRECT_SCORE", "TOTAL_GOALS"]
    handicap: int | None = Field(default=None, ge=-20, le=20)
    options: dict[Text, Decimal] = Field(min_length=1, max_length=64)
    declared_options: tuple[Text, ...] = Field(default=(), max_length=64)
    unit: Literal["DECIMAL_ODDS", "SP"]
    batch: EventKey

    @model_validator(mode="after")
    def validate_options(self) -> "LotteryMarket":
        if (self.play == "HANDICAP_WDL") != (self.handicap is not None):
            raise ValueError("handicap does not match market")
        if any(not value.is_finite() or not 0 < value <= 100000 for value in self.options.values()):
            raise ValueError("invalid market value")
        if len(self.declared_options) != len(set(self.declared_options)):
            raise ValueError("duplicate declared options")
        if self.declared_options and self.play != "CORRECT_SCORE":
            raise ValueError("fixed market does not accept custom options")
        expected = self.expected_options
        if expected and not self.options.keys() <= expected:
            raise ValueError("invalid market option")
        return self

    @property
    def expected_options(self) -> set[str]:
        if self.play in {"WDL", "HANDICAP_WDL"}:
            return {"H", "D", "A"}
        if self.play == "TOTAL_GOALS":
            return {"0", "1", "2", "3", "4", "5", "6", "7+"}
        return set(self.declared_options)


class Settlement(Contract):
    kind: Literal["SETTLEMENT"]
    business_date: date
    source_event_id: EventKey
    outcome: Literal["SETTLED", "VOID", "PENDING"]
    scope: Literal["REGULATION", "SOURCE_RULE"]
    goals_home: int | None = Field(default=None, ge=0, le=99)
    goals_away: int | None = Field(default=None, ge=0, le=99)


class GlobalFixture(Contract):
    kind: Literal["FIXTURE"]
    source_event_id: EventKey
    match_id: UUID
    local_date: date
    kickoff: AwareDatetime | None
    status: FixtureStatus


class GlobalResult(Contract):
    kind: Literal["RESULT"]
    source_event_id: EventKey
    match_id: UUID
    finished_at: AwareDatetime
    scope: Literal["REGULATION"]
    goals_home: int = Field(ge=0, le=99)
    goals_away: int = Field(ge=0, le=99)


class FactorObservation(Contract):
    kind: Literal["FACTOR"]
    source_event_id: EventKey
    match_id: UUID
    team_id: UUID
    player_id: UUID | None = None
    factor: Factor
    event_at: AwareDatetime
    published_at: AwareDatetime | None = None
    value: Literal[
        "CONFIRMED_STARTER", "EXPECTED_STARTER", "CONFIRMED_ABSENT",
        "REPORTED_ABSENT", "UNKNOWN", "PRESSING", "LOW_BLOCK", "ROTATION",
        "QUALIFICATION_POSSIBLE",
    ] | Annotated[int, Field(strict=True, ge=0, le=100)]
    unit: Literal["CATEGORY", "POSITION", "XG_HUNDREDTHS"] = "CATEGORY"
    revoked: bool = False

    @property
    def allowed_value(self) -> bool:
        if self.factor in {"LINEUP", "INJURY"} and self.player_id is None:
            return False
        options = {
            "LINEUP": {"CONFIRMED_STARTER", "EXPECTED_STARTER", "UNKNOWN"},
            "INJURY": {"CONFIRMED_ABSENT", "REPORTED_ABSENT", "UNKNOWN"},
            "TACTICS": {"PRESSING", "LOW_BLOCK", "ROTATION"},
            "NEWS": {"QUALIFICATION_POSSIBLE"},
        }
        units = {"RANK": "POSITION", "XG": "XG_HUNDREDTHS"}
        if self.factor in units:
            return self.unit == units[self.factor] and type(self.value) is int
        return self.unit == "CATEGORY" and self.value in options[self.factor]


LotteryRow = Annotated[LotteryFixture | LotteryMarket | Settlement, Field(discriminator="kind")]
FixtureRow = Annotated[
    GlobalFixture | GlobalResult | FactorObservation, Field(discriminator="kind")
]
Observation = (
    LotteryFixture | LotteryMarket | Settlement | GlobalFixture | GlobalResult | FactorObservation
)


class LotterySourceAdapter:
    def parse(self, raw: bytes) -> list[LotteryRow]:
        return TypeAdapter(list[LotteryRow]).validate_json(raw)


class FixtureSourceAdapter:
    def parse(self, raw: bytes) -> list[FixtureRow]:
        return TypeAdapter(list[FixtureRow]).validate_json(raw)


def approved_endpoint(url: str, host: str) -> bool:
    parts = urlsplit(url)
    return bool(
        parts.scheme == "https" and parts.hostname == host and host.isascii()
        and parts.netloc in {host, f"{host}:443"} and not parts.fragment
        and not parts.query and "." in host
        and all(label and label.replace("-", "").isalnum() for label in host.split("."))
        and not host.rsplit(".", 1)[-1].isdigit()
        and not host.endswith((".localhost", ".internal", ".local"))
    )


def fetch(
    url: str, host: str, token: str | None, *, timeout: float = 8,
    auth_header: str = "Authorization", params: dict[str, str] | None = None,
) -> bytes:
    """Fixed operator destination. No redirects, proxies, or client-supplied targets."""
    if not approved_endpoint(url, host):
        raise InputError("P3_ENDPOINT_NOT_APPROVED")
    headers = {}
    if token is not None:
        headers[auth_header] = f"Bearer {token}" if auth_header == "Authorization" else token
    with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False) as client:
        with client.stream("GET", url, headers=headers, params=params) as response:
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_bytes(chunk_size=65536):
                data.extend(chunk)
                if len(data) > MAX_BODY:
                    raise InputError("P3_RAW_TOO_LARGE")
            return bytes(data)


def normalize(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def candidates(
    conn: Connection, ns: Namespace, source: str, event: LotteryFixture, observed: datetime
) -> list[UUID]:
    if not event.competition or not event.season or not event.kickoff or event.stage:
        return []
    found = rows(conn, """
        SELECT m.id,h.name AS home,a.name AS away,
            ARRAY(SELECT t.normalized FROM fra.team_aliases t
                JOIN fra.data_sources s ON (s.namespace,s.id)=(t.namespace,t.source_id)
                WHERE t.namespace=m.namespace AND t.team_id=h.id
                AND t.competition_id=c.id AND s.source_key=:source
                AND :day BETWEEN t.valid_from AND t.valid_to) AS home_alias,
            ARRAY(SELECT t.normalized FROM fra.team_aliases t
                JOIN fra.data_sources s ON (s.namespace,s.id)=(t.namespace,t.source_id)
                WHERE t.namespace=m.namespace AND t.team_id=a.id
                AND t.competition_id=c.id AND s.source_key=:source
                AND :day BETWEEN t.valid_from AND t.valid_to) AS away_alias
        FROM fra.matches m
        JOIN fra.competitions c ON (c.namespace,c.id)=(m.namespace,m.competition_id)
        JOIN fra.seasons s ON (s.namespace,s.id)=(m.namespace,m.season_id)
        JOIN fra.teams h ON (h.namespace,h.id)=(m.namespace,m.home_id)
        JOIN fra.teams a ON (a.namespace,a.id)=(m.namespace,m.away_id)
        JOIN LATERAL (
            SELECT kickoff_utc,status FROM fra.match_revisions r
            WHERE (r.namespace,r.match_id)=(m.namespace,m.id)
            AND r.observed_at<=:observed AND r.available_at<=:observed
            ORDER BY r.revision DESC LIMIT 1
        ) r ON r.kickoff_utc=:kickoff AND r.status='SCHEDULED'
        WHERE m.namespace=:ns AND c.competition_key=:competition AND s.season_key=:season
        ORDER BY m.id LIMIT 2000
    """, ns=ns, source=source, day=event.business_date, observed=observed,
        kickoff=event.kickoff, competition=event.competition, season=event.season)
    return [
        row["id"] for row in found
        if normalize(event.home) in {normalize(v) for v in [row["home"], *row["home_alias"]]}
        and normalize(event.away) in {normalize(v) for v in [row["away"], *row["away_alias"]]}
    ]


def link(
    conn: Connection, ns: Namespace, source: str, key: str, match: UUID | None,
    state: str, actor: str, reason: str, options: list[UUID],
) -> None:
    conn.execute(text("""
        INSERT INTO fra.p3_links
            (namespace,source,external_key,match_id,state,actor,reason,candidates)
        VALUES (:ns,:source,:key,:match,:state,:actor,:reason,CAST(:options AS jsonb))
    """), dict(ns=ns, source=source, key=key, match=match, state=state, actor=actor,
               reason=reason, options=json_text(options)))


def review_link(
    conn: Connection, ns: Namespace, source: str, key: str, match: UUID | None,
    reason: str,
) -> None:
    # Serialize with ingest so subsequent source refreshes cannot erase a review.
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:source, 704))"),
                 {"source": f"{ns}:{source}"})
    event = one(conn, """
        SELECT id FROM fra.p3_observations WHERE namespace=:ns AND source=:source
        AND external_key=:key AND kind='LOTTERY' LIMIT 1
    """, ns=ns, source=source, key=key)
    if event is None:
        raise InputError("P3_LOTTERY_EVENT_UNKNOWN")
    try:
        with conn.begin_nested():
            link(conn, ns, source, key, match, "MATCHED" if match else "REVOKED",
                 "operator", reason, [])
    except IntegrityError as error:
        if getattr(error.orig, "sqlstate", None) == "23503":
            raise InputError("P3_MATCH_UNKNOWN") from None
        raise


def factor_key(record: FactorObservation) -> str:
    return f"{record.source_event_id}:{record.factor}:{record.team_id}:{record.player_id}"


def associate(
    conn: Connection, history: Connection, ns: Namespace, source: str,
    record: LotteryFixture, observed: datetime,
) -> None:
    reviewed = one(conn, """
        SELECT actor,state,match_id,candidates FROM fra.p3_links WHERE namespace=:ns
          AND source=:source AND external_key=:key ORDER BY id DESC LIMIT 1
    """, ns=ns, source=source, key=record.key)
    if reviewed and reviewed["actor"] == "operator":
        return
    options = candidates(history, ns, source, record, observed)
    state = "MATCHED" if len(options) == 1 else "AMBIGUOUS" if options else "UNMATCHED"
    if (reviewed and reviewed["state"] == state
            and reviewed["candidates"] == list(map(str, options))):
        return
    link(conn, ns, source, record.key, options[0] if len(options) == 1 else None,
         state, "automatic", "EXACT_COMPETITION_SEASON_TEAMS_KICKOFF", options)


def store(
    conn: Connection, ns: Namespace, source: str, raw: bytes,
    *, mode: Literal["FULL", "DELTA"] = "DELTA", history: Connection | None = None,
    source_as_of: datetime | None = None, capture_sha: str | None = None,
) -> int:
    if len(raw) > MAX_BODY:
        raise InputError("P3_RAW_TOO_LARGE")
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:source, 704))"),
                 {"source": f"{ns}:{source}"})
    info = one(conn, """
        SELECT * FROM fra.p3_sources WHERE namespace=:ns AND source=:source FOR UPDATE
    """, ns=ns, source=source)
    if not info or not info["enabled"] or not info["permission_ref"]:
        raise InputError("P3_SOURCE_UNAUTHORIZED")
    records: list[Observation] = (
        list(LotterySourceAdapter().parse(raw)) if info["kind"] == "LOTTERY"
        else list(FixtureSourceAdapter().parse(raw))
    )
    if len(records) > 5000:
        raise InputError("P3_SOURCE_ROW_LIMIT")
    digest = sha256(raw).hexdigest()
    stamp = one(conn, """
        INSERT INTO fra.p3_raw(namespace,source,sha256,body) VALUES (:ns,:source,:sha,:body)
        ON CONFLICT DO NOTHING RETURNING observed_at
    """, ns=ns, source=source, sha=digest, body=raw)
    observed = (
        stamp["observed_at"] if stamp else conn.exec_driver_sql(
            "SELECT clock_timestamp()"
        ).scalar_one()
    )
    keys = [
        record.key if isinstance(record, LotteryFixture) else factor_key(record)
        for record in records if isinstance(record, (LotteryFixture, FactorObservation))
    ]
    if source_as_of is not None or ns != Namespace.REAL:
        conn.execute(text("""
            INSERT INTO fra.p3_source_receipts
                (namespace,source,observed_at,mode,sha256,event_keys,source_as_of)
            VALUES(:ns,:source,:at,:mode,:sha,CAST(:keys AS jsonb),:issued)
        """), dict(ns=ns, source=source, at=observed, mode=mode, sha=capture_sha or digest,
                   keys=json_text(keys),
                   issued=source_as_of))
    conn.execute(text("""
        UPDATE fra.p3_sources SET last_seen=:at WHERE namespace=:ns AND source=:source
    """), dict(at=observed, ns=ns, source=source))
    inserted = 0
    seen: set[tuple[str, str]] = set()
    for record in sorted(records, key=lambda row: row.kind != "LOTTERY"):
        if isinstance(record, (LotteryFixture, Settlement, LotteryMarket)):
            key = identity(record.business_date, record.source_event_id)
        else:
            key = record.source_event_id
        match = getattr(record, "match_id", None)
        if isinstance(record, LotteryMarket):
            key = f"{key}:{record.play}:{record.handicap}:{record.batch}"
        elif isinstance(record, FactorObservation):
            key = factor_key(record)
            if not record.allowed_value:
                raise InputError("P3_FACTOR_VALUE_INVALID")
        if (record.kind, key) in seen:
            raise InputError("P3_DUPLICATE_SOURCE_IDENTITY")
        seen.add((record.kind, key))
        body = record.model_dump(mode="json")
        if isinstance(record, LotteryMarket):
            body["complete"] = bool(record.expected_options == record.options.keys())
        previous = one(conn, """
            SELECT sha256 FROM fra.p3_observations
            WHERE namespace=:ns AND source=:source AND external_key=:key AND kind=:kind
            ORDER BY observed_at DESC,id DESC LIMIT 1
        """, ns=ns, source=source, key=key, kind=record.kind)
        checksum = json_hash(body)
        if isinstance(record, LotteryFixture):
            associate(conn, history or conn, ns, source, record, observed)
        if previous and previous["sha256"] == checksum:
            continue
        record_id = uuid5(
            NAMESPACE_URL, f"fra/p3/{ns}/{source}/{record.kind}/{key}/{observed.isoformat()}",
        )
        conn.execute(text("""
            INSERT INTO fra.p3_observations
            (id,namespace,source,raw_sha256,external_key,kind,match_id,
             observed_at,available_at,sha256,body)
            VALUES (:id,:ns,:source,:raw,:key,:kind,:match,:at,:at,:sha,CAST(:body AS jsonb))
        """), dict(id=record_id, ns=ns, source=source, raw=digest, key=key, kind=record.kind,
                   match=match, at=observed, sha=checksum, body=json.dumps(body)))
        inserted += 1
    return inserted
