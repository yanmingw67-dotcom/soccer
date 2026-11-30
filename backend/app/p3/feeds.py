"""Per-source configuration and receipt freshness for trusted imports."""

import json
from collections.abc import Callable
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import AwareDatetime, Field, SecretStr, TypeAdapter
from sqlalchemy import Engine, text

from backend.app.db.history import one
from backend.app.ingest.contracts import Contract, InputError, Key, Namespace, json_text
from backend.app.p3.config import P3Settings
from backend.app.p3.live_import import LiveImporter
from backend.app.p3.sources import fetch, store

Mode = Literal["FULL", "DELTA"]

# At any earlier cutoff, later full-list omissions and transport failures are invisible.
# At publication, callers evaluate this again with the current time.
LOTTERY_FRESH = """
    AND EXISTS (
        SELECT 1 FROM fra.p3_source_receipts r
        WHERE (r.namespace,r.source)=(o.namespace,o.source)
          AND r.observed_at BETWEEN o.observed_at AND :point
          AND COALESCE(r.source_as_of,r.observed_at) >
              :point - s.freshness_seconds * interval '1 second'
          AND jsonb_exists(r.event_keys,o.external_key)
          AND NOT EXISTS (
             SELECT 1 FROM fra.p3_source_attempts failed
             WHERE (failed.namespace,failed.source)=(r.namespace,r.source)
               AND failed.error_code IS NOT NULL AND failed.finished_at<=:point
               AND failed.finished_at>=r.observed_at
          )
          AND NOT EXISTS (
             SELECT 1 FROM fra.p3_source_receipts full_list
             WHERE (full_list.namespace,full_list.source)=(r.namespace,r.source)
               AND full_list.mode='FULL' AND full_list.id>r.id AND full_list.observed_at<=:point
          )
    )
"""


class Feed(Contract):
    key: Key
    url: str
    host: str
    token: SecretStr | None = None
    mode: Mode
    interval: int = Field(ge=30, le=86400)
    freshness: int = Field(ge=30, le=604800)
    daily_requests: int = Field(ge=1, le=10000)
    timeout: float = Field(default=8, gt=0, le=20)
    retry: bool = False


def configured(path: Path | None, config: P3Settings) -> tuple[Feed, ...]:
    if path:
        values = TypeAdapter(tuple[Feed, ...]).validate_json(path.read_bytes())
    elif config.source_key and config.source_refresh_enabled:
        values = (Feed(
            key=config.source_key, mode="DELTA", url=config.source_url, host=config.source_host,
            token=config.source_token, interval=config.source_min_interval,
            freshness=min(604800, config.source_min_interval * 3), daily_requests=100,
        ),)
    else:
        return ()
    if len(values) > 32 or len({value.key for value in values}) != len(values):
        raise InputError("P3_FEED_CONFIGURATION_INVALID")
    return values


def ingest_payload(
    engine: Engine, ns: Namespace, source: str, raw: bytes, mode: Mode,
    *, live: LiveImporter | None, freshness: int = 900,
) -> dict[str, Any]:
    if len(raw) > 2 * 1024 * 1024:
        raise InputError("P3_RAW_TOO_LARGE")
    with engine.begin() as conn:
        # Transaction locks span both the formal importer and the operational receipt.
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:scope, 711))"),
                     {"scope": f"{ns}:{source}"})
        info = one(conn, """
            SELECT kind,permission_ref FROM fra.p3_sources
            WHERE namespace=:ns AND source=:source AND enabled AND permission_ref<>''
            FOR UPDATE
        """, ns=ns, source=source)
        if info is None:
            raise InputError("P3_SOURCE_UNAUTHORIZED")
        parsed = json.loads(raw)
        captured_hash = sha256(raw).hexdigest()
        issued = None
        if isinstance(parsed, dict) and parsed.get("generated_at") is not None:
            issued = TypeAdapter(AwareDatetime).validate_python(parsed["generated_at"])
            now = conn.exec_driver_sql("SELECT clock_timestamp()").scalar_one()
            if not now - timedelta(seconds=freshness) < issued <= now:
                raise InputError("P3_SOURCE_SNAPSHOT_STALE")
            previous = one(conn, """
                SELECT source_as_of,sha256 FROM fra.p3_source_receipts
                WHERE namespace=:ns AND source=:source AND source_as_of IS NOT NULL
                ORDER BY source_as_of DESC LIMIT 1
            """, ns=ns, source=source)
            if previous and issued < previous["source_as_of"]:
                raise InputError("P3_SOURCE_SNAPSHOT_OUT_OF_ORDER")
            if (previous and issued == previous["source_as_of"]
                    and previous["sha256"] != captured_hash):
                raise InputError("P3_SOURCE_TIMESTAMP_CONFLICT")
        if ns == Namespace.REAL and isinstance(parsed, dict) and issued is None:
            raise InputError("P3_SOURCE_SNAPSHOT_TIMESTAMP_REQUIRED")
        if info["kind"] == "FIXTURE" and isinstance(parsed, dict) and "fixtures" in parsed:
            if live is None or parsed.get("mode") != mode:
                raise InputError("P3_LIVE_IMPORTER_NOT_CONFIGURED")
            report = live.load(ns, source, info["permission_ref"], raw)
            complete = not report["quarantined"] and all(
                not row.get("counts", {}).get("rejected")
                for row in report["imports"]
            )
            observed = conn.exec_driver_sql("SELECT clock_timestamp()").scalar_one()
            if complete:
                conn.execute(text("""
                    INSERT INTO fra.p3_source_receipts
                    (namespace,source,observed_at,mode,sha256,event_keys,source_as_of)
                    VALUES(:ns,:source,:at,:mode,:sha,CAST(:keys AS jsonb),:issued)
                """), dict(ns=ns, source=source, at=observed, mode=mode,
                           sha=captured_hash, keys=json_text(report["event_keys"]),
                           issued=issued))
            conn.execute(text("""
                UPDATE fra.p3_sources SET last_seen=:observed,freshness_seconds=:fresh,
                    last_failure=CASE WHEN :complete THEN last_failure ELSE :observed END,
                    last_error=CASE WHEN :complete THEN NULL ELSE 'P3_LIVE_QUARANTINE' END
                WHERE namespace=:ns AND source=:source
            """), dict(ns=ns, source=source, observed=observed, fresh=freshness, complete=complete))
            return dict(report)
        if isinstance(parsed, dict):
            if (set(parsed) - {"mode", "records", "generated_at"}
                    or "records" not in parsed or parsed.get("mode") != mode):
                raise InputError("P3_SOURCE_SNAPSHOT_MODE")
            if info["kind"] == "FIXTURE" and (
                not isinstance(parsed["records"], list)
                or any(not isinstance(row, dict) or row.get("kind") != "FACTOR"
                       for row in parsed["records"])
            ):
                raise InputError("P3_SOURCE_SNAPSHOT_MODE")
            # Preserve the exact transport body alongside the normalized row corpus.
            conn.execute(text("""
                INSERT INTO fra.p3_raw(namespace,source,sha256,body) VALUES(:ns,:src,:sha,:raw)
                ON CONFLICT DO NOTHING
            """), dict(ns=ns, src=source, sha=captured_hash, raw=raw))
            raw = json_text(parsed["records"]).encode()
        if info["kind"] == "LOTTERY" and live is not None:
            with live.engine.connect() as history:
                count = store(conn, ns, source, raw, mode=mode, history=history,
                              source_as_of=issued, capture_sha=captured_hash)
        else:
            count = store(conn, ns, source, raw, mode=mode,
                          source_as_of=issued, capture_sha=captured_hash)
        conn.execute(text("""
            UPDATE fra.p3_sources SET freshness_seconds=:fresh,last_error=NULL
            WHERE namespace=:ns AND source=:source
        """), dict(ns=ns, source=source, fresh=freshness))
        return {"observations": count}


class FeedRunner:
    def __init__(
        self, engine: Engine, ns: Namespace, live: LiveImporter | None,
        request: Callable[..., bytes] = fetch,
    ) -> None:
        self.engine, self.ns, self.live, self.request = engine, ns, live, request

    def reserve(self, feed: Feed, *, probe: bool, retry: bool) -> int:
        with self.engine.begin() as conn:
            source = one(conn, """
                SELECT connected FROM fra.p3_sources WHERE namespace=:ns AND source=:source
                AND enabled AND permission_ref<>'' FOR UPDATE
            """, ns=self.ns, source=feed.key)
            if source is None or not (probe or source["connected"]):
                raise InputError("P3_SOURCE_UNAUTHORIZED")
            budget = one(conn, """
                SELECT count(*) FILTER(WHERE started_at>=
                    date_trunc('day',clock_timestamp(),'Asia/Shanghai')) AS calls,
                  max(started_at) AS latest,clock_timestamp() AS now
                FROM fra.p3_source_attempts WHERE namespace=:ns AND source=:source
            """, ns=self.ns, source=feed.key)
            assert budget is not None
            last: datetime | None = budget["latest"]
            if budget["calls"] >= feed.daily_requests:
                raise InputError("P3_SOURCE_BUDGET_LIMIT")
            if last and not retry and (budget["now"] - last).total_seconds() < feed.interval:
                raise InputError("P3_SOURCE_RATE_LIMIT")
            row = one(conn, """
                INSERT INTO fra.p3_source_attempts(namespace,source) VALUES(:ns,:source)
                RETURNING id
            """, ns=self.ns, source=feed.key)
            assert row is not None
            return int(row["id"])

    def refresh(self, feed: Feed, *, probe: bool = False) -> dict[str, Any]:
        for index in range(2 if feed.retry else 1):
            attempt = self.reserve(feed, probe=probe, retry=index > 0)
            error = None
            retryable = False
            try:
                raw = self.request(feed.url, feed.host,
                                   feed.token.get_secret_value() if feed.token else None,
                                   timeout=feed.timeout)
                if self.ns == Namespace.REAL and not isinstance(json.loads(raw), dict):
                    raise InputError("P3_SOURCE_SNAPSHOT_TIMESTAMP_REQUIRED")
                report = ingest_payload(self.engine, self.ns, feed.key, raw, feed.mode,
                                        live=self.live, freshness=feed.freshness)
            except httpx.HTTPStatusError as fault:
                code = fault.response.status_code
                error = "P3_SOURCE_UNAVAILABLE"
                retryable = code == 429 or code >= 500
            except httpx.TransportError:
                error, retryable = "P3_SOURCE_UNAVAILABLE", True
            except InputError as fault:
                error = fault.code
            except (ValueError, TypeError):
                error = "P3_SOURCE_SCHEMA"
            with self.engine.begin() as conn:
                conn.execute(text("""
                    UPDATE fra.p3_source_attempts SET finished_at=clock_timestamp(),error_code=:err
                    WHERE id=:id
                """), dict(id=attempt, err=error))
                if error:
                    conn.execute(text("""
                        UPDATE fra.p3_sources SET last_failure=clock_timestamp(),last_error=:err
                        WHERE namespace=:ns AND source=:source
                    """), dict(ns=self.ns, source=feed.key, err=error))
                elif probe:
                    conn.execute(text("""
                        UPDATE fra.p3_sources SET connected=true
                        WHERE namespace=:ns AND source=:source
                    """), dict(ns=self.ns, source=feed.key))
            if not error:
                return report
            if not retryable or not feed.retry or index:
                raise InputError(error)
        raise AssertionError("bounded source attempts")
