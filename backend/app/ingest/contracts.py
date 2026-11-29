import hashlib
import json
import re
import unicodedata
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

MAX_BYTES = 16 * 1024 * 1024
MAX_ROWS = 20_000
POLICY_VERSION = "p1-v1"
Key = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,79}$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Hash = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class Namespace(StrEnum):
    REAL = "REAL"
    SIMULATED = "SIMULATED"
    TEST = "TEST"


class Status(StrEnum):
    SCHEDULED = "SCHEDULED"
    POSTPONED = "POSTPONED"
    CANCELLED = "CANCELLED"
    ABANDONED = "ABANDONED"
    FINISHED = "FINISHED"
    AWARDED = "AWARDED"
    UNKNOWN = "UNKNOWN"


class InputError(ValueError):
    def __init__(self, code: str, *fields: str) -> None:
        super().__init__(code)
        self.code = code
        self.fields = fields


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Source(Contract):
    source_key: Key
    namespace: Namespace = Namespace.REAL
    name: Text
    terms_status: Literal["APPROVED", "UNKNOWN", "RESTRICTED", "FIXTURE"]
    terms_ref: Text
    verified_at: datetime
    allowed_use: Text
    coverage: Text
    enabled: bool = True

    @model_validator(mode="after")
    def verify(self) -> "Source":
        self.verified_at = utc(self.verified_at)
        if (self.namespace == Namespace.REAL) == (self.terms_status == "FIXTURE"):
            raise ValueError("source category mismatch")
        if self.namespace == Namespace.REAL:
            check_uri(self.terms_ref)
        return self


class Alias(Contract):
    alias: Text
    team_key: Key
    name: Text
    valid_from: date
    valid_to: date
    reviewed_by: Text
    evidence: Text


class Fields(Contract):
    division: Text = "Div"
    date: Text = "Date"
    time: Text | None = "Time"
    home: Text = "HomeTeam"
    away: Text = "AwayTeam"
    goals_home: Text = "FTHG"
    goals_away: Text = "FTAG"
    result: Text | None = "FTR"
    status: Text | None = "Status"
    match_id: Text | None = "MatchID"
    schedule_available: Text | None = "ScheduleAvailableAt"
    schedule_evidence: Text | None = "ScheduleEvidence"
    result_available: Text | None = "ResultAvailableAt"
    result_evidence: Text | None = "ResultEvidence"
    result_event: Text | None = "ResultEventAt"
    revision_evidence: Text | None = "RevisionEvidence"
    venue: Text | None = "Venue"
    neutral: Text | None = "Neutral"


class Manifest(Contract):
    schema_version: Literal[1] = 1
    adapter: Literal["football-data", "openfootball-csv", "mapped-csv"]
    parser_version: Literal["1"] = "1"
    mapping_version: Key
    source_key: Key
    dataset_kind: Namespace = Namespace.REAL
    competition_key: Key
    country: Text
    season_key: Key
    starts_on: date
    ends_on: date
    expected_matches: int | None = Field(default=None, gt=0, le=MAX_ROWS)
    provider_competition: Text
    provider_season: Text
    source_timezone: Text
    encoding: Literal["utf-8", "utf-8-sig", "cp1252"] = "utf-8-sig"
    date_format: Literal["%Y-%m-%d", "%d/%m/%Y", "%d/%m/%y"]
    time_precision: Literal["DATE", "MINUTE", "MIXED"]
    status_semantics: Literal["EXPLICIT", "REGULATION_SCORE_MEANS_FINISHED"]
    identity: Literal["PROVIDER_ID", "DOUBLE_ROUND_ROBIN"]
    identity_evidence: Text
    authorization_ref: Text
    uri: Text
    filename: Text
    csv_sha256: Hash | None = None
    upstream_sha256: Hash | None = None
    upstream_uri: Text | None = None
    fields: Fields = Field(default_factory=Fields)
    aliases: list[Alias] = Field(max_length=2000)
    conservative_approval: Text | None = None
    conservative_rows: list[Hash] = Field(default_factory=list, max_length=MAX_ROWS)
    conservative_exclusions: list[tuple[Key, Key]] = Field(default_factory=list)

    @model_validator(mode="after")
    def verify(self) -> "Manifest":
        ZoneInfo(self.source_timezone)
        if self.starts_on > self.ends_on:
            raise ValueError("season range invalid")
        if self.identity == "DOUBLE_ROUND_ROBIN" and not self.expected_matches:
            raise ValueError("league size required for the double round robin identity")
        if self.filename in {".", ".."} or re.search(r"[/\\\x00-\x1f]", self.filename):
            raise ValueError("filename must be a basename")
        if self.dataset_kind == Namespace.REAL:
            check_uri(self.authorization_ref)
        if self.csv_sha256 is None and self.dataset_kind == Namespace.REAL:
            raise ValueError("real input SHA-256 pin required")
        check_uri(self.uri)
        if bool(self.upstream_sha256) != bool(self.upstream_uri):
            raise ValueError("upstream metadata incomplete")
        if self.upstream_uri:
            check_uri(self.upstream_uri)
        return self


def check_uri(value: str) -> None:
    url = urlsplit(value)
    if (
        url.scheme not in {"https", "file", "urn"}
        or url.query
        or url.username
        or url.password
        or url.scheme == "https"
        and not url.hostname
        or url.scheme == "file"
    ):
        raise ValueError("expected a public HTTPS URL or non-path URN")


def normalized(value: str) -> str:
    return " ".join(unicodedata.normalize("NFC", value).casefold().split())


def utc(value: datetime) -> datetime:
    if value.utcoffset() is None:
        raise InputError("NAIVE_TIME")
    return value.astimezone(UTC)


def json_text(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def json_hash(value: Any) -> str:
    return digest(json_text(value).encode())


def local_clock(day: date, clock: time, zone: str) -> datetime:
    naive = datetime.combine(day, clock)
    tz = ZoneInfo(zone)
    possibilities = {
        instant
        for fold in (0, 1)
        if (instant := naive.replace(tzinfo=tz, fold=fold).astimezone(UTC))
        .astimezone(tz)
        .replace(tzinfo=None)
        == naive
    }
    if len(possibilities) != 1:
        raise InputError("DST_UNRESOLVED", "time")
    return possibilities.pop()


def date_cutoff(day: date, zone: str) -> datetime:
    return local_clock(day, time.min, zone)


def conservative_bound(day: date, zone: str) -> datetime:
    return date_cutoff(day + timedelta(days=2), zone)
