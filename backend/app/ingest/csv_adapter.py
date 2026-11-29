import csv
import io
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Protocol

from backend.app.ingest.contracts import (
    MAX_BYTES,
    MAX_ROWS,
    InputError,
    Manifest,
    Status,
    local_clock,
    utc,
)


@dataclass(frozen=True)
class Record:
    line_number: int
    cells: tuple[str, ...]
    values: dict[str, str]


@dataclass(frozen=True)
class Fixture:
    day: date
    kickoff: datetime | None
    home: str
    away: str
    goals_home: int | None
    goals_away: int | None
    status: Status
    provider_id: str
    schedule_at: datetime | None
    schedule_evidence: str
    result_at: datetime | None
    result_evidence: str
    result_event: datetime | None
    revision_evidence: str
    venue: str
    neutral: bool | None


class ProviderAdapter(Protocol):
    def records(self, content: bytes, manifest: Manifest) -> Iterator[Record]: ...
    def fixture(self, record: Record, manifest: Manifest) -> Fixture: ...


class CsvAdapter:
    def records(self, content: bytes, manifest: Manifest) -> Iterator[Record]:
        if not 0 < len(content) <= MAX_BYTES:
            raise InputError("INPUT_SIZE")
        try:
            decoded = content.decode(manifest.encoding, errors="strict")
            if "\0" in decoded:
                raise InputError("CSV_ENCODING")
            reader = csv.reader(io.StringIO(decoded, newline=""), strict=True)
            header = [value.strip() for value in next(reader, [])]
            fields = manifest.fields
            mandatory = [
                fields.division,
                fields.date,
                fields.home,
                fields.away,
                fields.goals_home,
                fields.goals_away,
            ]
            if manifest.identity == "PROVIDER_ID":
                mandatory.append(fields.match_id or "")
            if manifest.status_semantics == "EXPLICIT":
                mandatory.append(fields.status or "")
            if manifest.time_precision == "MINUTE":
                mandatory.append(fields.time or "")
            mapped = [value for value in fields.model_dump().values() if value]
            if (
                not header
                or "" in header
                or len(header) != len(set(header))
                or len(mapped) != len(set(mapped))
                or not set(mandatory).issubset(header)
            ):
                raise InputError("CSV_HEADER")
            line_number = reader.line_num + 1
            for index, cells in enumerate(reader, 1):
                if index > MAX_ROWS:
                    raise InputError("CSV_ROW_LIMIT")
                values = dict(zip(header, cells, strict=True)) if len(cells) == len(header) else {}
                if cells == header:
                    values = {}
                yield Record(line_number, tuple(cells), values)
                line_number = reader.line_num + 1
        except UnicodeError:
            raise InputError("CSV_ENCODING") from None
        except csv.Error:
            raise InputError("CSV_SYNTAX") from None

    def fixture(self, record: Record, manifest: Manifest) -> Fixture:
        fields = manifest.fields

        def value(column: str | None) -> str:
            return record.values.get(column or "", "").strip()

        if not record.values:
            raise InputError("CSV_ROW_SHAPE")
        if value(fields.division) != manifest.provider_competition:
            raise InputError("SOURCE_DIVISION", "division")
        try:
            raw_date = value(fields.date)
            day = datetime.strptime(raw_date, manifest.date_format).date()
            if day.strftime(manifest.date_format) != raw_date:
                raise ValueError
        except ValueError:
            raise InputError("INVALID_DATE", "date") from None
        if not manifest.starts_on <= day <= manifest.ends_on:
            raise InputError("DATE_OUTSIDE_SEASON", "date")
        raw_time = value(fields.time)
        kickoff = None
        if raw_time and manifest.time_precision != "DATE":
            if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", raw_time):
                raise InputError("INVALID_LOCAL_TIME", "time")
            kickoff = local_clock(day, time.fromisoformat(raw_time), manifest.source_timezone)
        elif manifest.time_precision == "MINUTE":
            raise InputError("MISSING_LOCAL_TIME", "time")
        elif raw_time:
            raise InputError("PRECISION_MISMATCH", "time")
        home, away = value(fields.home), value(fields.away)
        if not home or not away:
            raise InputError("MISSING_TEAM", "home", "away")
        goals_home = score(value(fields.goals_home))
        goals_away = score(value(fields.goals_away))
        if (goals_home is None) != (goals_away is None):
            raise InputError("INCOMPLETE_SCORE", "goals_home", "goals_away")
        raw_status = value(fields.status)
        if not raw_status and manifest.status_semantics == "REGULATION_SCORE_MEANS_FINISHED":
            raw_status = "FINISHED" if goals_home is not None else "UNKNOWN"
        try:
            status = Status(raw_status or "UNKNOWN")
        except ValueError:
            raise InputError("STATUS_UNKNOWN", "status") from None
        result = value(fields.result)
        if status == Status.FINISHED:
            if goals_home is None or goals_away is None:
                raise InputError("MISSING_SCORE", "goals_home", "goals_away")
            expected = "H" if goals_home > goals_away else "A" if goals_away > goals_home else "D"
            if fields.result and fields.result in record.values and result != expected:
                raise InputError("FTR_CONFLICT", "result")
        elif goals_home is not None or result:
            # The raw row preserves any reported score of a nonstandard outcome.
            goals_home = goals_away = None
        neutral = value(fields.neutral)
        if neutral not in {"", "true", "false"}:
            raise InputError("INVALID_NEUTRAL", "neutral")
        provider_id = value(fields.match_id)
        if (manifest.identity == "PROVIDER_ID" and not provider_id) or len(provider_id) > 120:
            raise InputError("INVALID_PROVIDER_ID", "match_id")
        return Fixture(
            day,
            kickoff,
            home,
            away,
            goals_home,
            goals_away,
            status,
            provider_id,
            stamp(value(fields.schedule_available)),
            value(fields.schedule_evidence),
            stamp(value(fields.result_available)),
            value(fields.result_evidence),
            stamp(value(fields.result_event)),
            value(fields.revision_evidence),
            value(fields.venue),
            None if not neutral else neutral == "true",
        )


def score(raw: str) -> int | None:
    if not raw:
        return None
    if not re.fullmatch(r"[0-9]{1,9}", raw):
        raise InputError("INVALID_SCORE", "goals")
    return int(raw)


def stamp(raw: str) -> datetime | None:
    if not raw:
        return None
    try:
        return utc(datetime.fromisoformat(raw))
    except ValueError as exc:
        if isinstance(exc, InputError):
            raise
        raise InputError("INVALID_TIMESTAMP") from None
