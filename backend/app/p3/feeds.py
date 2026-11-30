"""Per-source configuration and receipt freshness for trusted imports."""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import AwareDatetime, Field, SecretStr, TypeAdapter, model_validator
from sqlalchemy import Connection, Engine, text

from backend.app.db.history import one
from backend.app.ingest.contracts import Contract, InputError, Key, Namespace, json_text
from backend.app.p3.config import P3Settings
from backend.app.p3.live_import import LiveImporter
from backend.app.p3.native_sources import ROUTES, NativeFeed, normalize_native
from backend.app.p3.sources import MAX_BODY, fetch, store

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
    url: str = ""
    host: str = ""
    token: SecretStr | None = None
    mode: Mode
    interval: int = Field(ge=30, le=86400)
    freshness: int = Field(ge=30, le=604800)
    daily_requests: int = Field(ge=1, le=10000)
    timeout: float = Field(default=8, gt=0, le=20)
    retry: bool = False
    native: NativeFeed | None = None

    @model_validator(mode="after")
    def transport(self) -> "Feed":
        if self.native:
            if self.url or self.host or self.token or self.mode != "FULL" or self.retry:
                raise ValueError(
                    "native feed requires a fixed route, FULL mode and no immediate retry"
                )
        elif not self.url or not self.host:
            raise ValueError("normalized feed URL and host required")
        return self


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


def check_factor_targets(
    history: Connection, ns: Namespace, native: NativeFeed, issued: datetime | None,
    records: list[dict[str, Any]],
) -> None:
    included = {record["match_id"] for record in records}
    for target in native.targets:
        if str(target.match) not in included:
            continue
        identity = one(history, """
            SELECT m.home_id,m.away_id,r.kickoff_utc,r.status,
                   c.competition_key,s.season_key
            FROM fra.matches m
            JOIN fra.competitions c ON (c.namespace,c.id)=(m.namespace,m.competition_id)
            JOIN fra.seasons s ON (s.namespace,s.id)=(m.namespace,m.season_id)
            JOIN LATERAL (
               SELECT v.kickoff_utc,v.status FROM fra.match_revisions v
               WHERE (v.namespace,v.match_id)=(m.namespace,m.id)
                 AND v.available_at<=:at AND v.observed_at<=:at
               ORDER BY v.revision DESC LIMIT 1
            ) r ON true
            WHERE m.namespace=:ns AND m.id=:match
        """, ns=ns, match=target.match, at=issued)
        if identity is None or (
            identity["home_id"], identity["away_id"], identity["kickoff_utc"],
            identity["status"], identity["competition_key"], identity["season_key"],
        ) != (
            target.home_id, target.away_id, target.kickoff, "SCHEDULED",
            native.competition_key, native.season_key,
        ):
            raise InputError("P3_NATIVE_FACTOR_TARGET_UNVERIFIED")


def ingest_payload(
    engine: Engine, ns: Namespace, source: str, raw: bytes, mode: Mode,
    *, live: LiveImporter | None, freshness: int = 900,
    upstream: bytes | None = None, native: NativeFeed | None = None,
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
        captured_hash = sha256(upstream if upstream is not None else raw).hexdigest()
        if native and (info["kind"] != "FIXTURE" or info["permission_ref"] != native.approval_ref):
            raise InputError("P3_SOURCE_UNAUTHORIZED")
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
            report = live.load(ns, source, info["permission_ref"], raw, upstream=upstream)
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
            if native:
                if ns != Namespace.REAL and live:
                    # Only the existing isolated test importer can see TEST match history.
                    with live.engine.connect() as history:
                        check_factor_targets(history, ns, native, issued, parsed["records"])
                else:
                    check_factor_targets(conn, ns, native, issued, parsed["records"])
            # Preserve the exact transport body alongside the normalized row corpus.
            if upstream is None:
                conn.execute(text("""
                    INSERT INTO fra.p3_raw(namespace,source,sha256,body)
                    VALUES(:ns,:src,:sha,:raw) ON CONFLICT DO NOTHING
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
        request: Callable[..., bytes] = fetch, *,
        config: P3Settings | None = None, native_request: Callable[..., bytes] | None = None,
    ) -> None:
        self.engine, self.ns, self.live, self.request = engine, ns, live, request
        self.config = config
        self.native_request = native_request

    def native_access(self, native: NativeFeed) -> tuple[SecretStr, int]:
        if self.config is None or (self.ns != Namespace.REAL and self.native_request is None):
            raise InputError("P3_SOURCE_UNAUTHORIZED")
        if native.provider == "football-data-v4":
            key, limit = self.config.football_data_key, self.config.football_data_daily_requests
        else:
            key, limit = self.config.api_football_key, self.config.api_football_daily_requests
        if not key or not key.get_secret_value() or not limit:
            raise InputError("P3_NATIVE_ACCESS_NOT_CONFIGURED")
        return key, limit

    def reserve(self, feed: Feed, *, probe: bool, retry: bool) -> int:
        native = feed.native
        provider = native.provider if native else None
        provider_limit = self.native_access(native)[1] if native else 0
        if native and native.resource == "fixtures" and (
            not self.live or not self.live.admits_scope(
                self.ns, feed.key, native.approval_ref, str(native.league),
                str(native.season_id or native.season),
            )
        ):
            raise InputError("P3_LIVE_IMPORTER_NOT_CONFIGURED")
        with self.engine.begin() as conn:
            if provider:
                conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:scope, 712))"),
                             {"scope": f"{self.ns}:{provider}"})
            source = one(conn, """
                SELECT connected,kind,permission_ref FROM fra.p3_sources
                WHERE namespace=:ns AND source=:source AND enabled AND permission_ref<>'' FOR UPDATE
            """, ns=self.ns, source=feed.key)
            if source is None or not (probe or source["connected"]):
                raise InputError("P3_SOURCE_UNAUTHORIZED")
            if native:
                if source["kind"] != "FIXTURE" or source["permission_ref"] != native.approval_ref:
                    raise InputError("P3_SOURCE_UNAUTHORIZED")
                quota = one(conn, """
                    SELECT count(*) FILTER (
                        WHERE started_at>=clock_timestamp()-interval '24 hours'
                    ) AS calls, max(started_at) AS latest, clock_timestamp() AS now
                    FROM fra.p3_source_attempts WHERE native_provider=:provider AND namespace=:ns
                """, provider=provider, ns=self.ns)
                assert quota is not None
                if quota["calls"] >= provider_limit:
                    raise InputError("P3_SOURCE_BUDGET_LIMIT")
                if quota["latest"] and (quota["now"] - quota["latest"]).total_seconds() < 6:
                    raise InputError("P3_SOURCE_RATE_LIMIT")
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
                INSERT INTO fra.p3_source_attempts
                    (namespace,source,native_provider,native_resource)
                VALUES(:ns,:source,:provider,:resource) RETURNING id
            """, ns=self.ns, source=feed.key, provider=provider,
                resource=native.resource if native else None)
            assert row is not None
            return int(row["id"])

    def capture_native(
        self, feed: Feed, attempt: int, raw: bytes,
    ) -> datetime:
        if len(raw) > MAX_BODY:
            raise InputError("P3_RAW_TOO_LARGE")
        with self.engine.begin() as conn:
            observed: datetime = conn.exec_driver_sql("SELECT clock_timestamp()").scalar_one()
            digest = sha256(raw).hexdigest()
            conn.execute(text("""
                INSERT INTO fra.p3_raw(namespace,source,sha256,body,observed_at)
                VALUES(:ns,:source,:digest,:raw,:at) ON CONFLICT DO NOTHING
            """), dict(ns=self.ns, source=feed.key, digest=digest, raw=raw, at=observed))
            conn.execute(text("""
                UPDATE fra.p3_source_attempts SET native_sha256=:digest WHERE id=:id
            """), dict(id=attempt, digest=digest))
        return observed

    def refresh(self, feed: Feed, *, probe: bool = False) -> dict[str, Any]:
        native = feed.native
        # Native bursts share a supplier quota. Retries use a later refresh slot.
        retry_enabled = feed.retry and native is None
        for index in range(2 if retry_enabled else 1):
            attempt = self.reserve(feed, probe=probe, retry=index > 0)
            error = None
            retryable = False
            issues: list[dict[str, str]] | None = None
            try:
                if native:
                    key, _ = self.native_access(native)
                    url, host, params = native.request(datetime.now(UTC))
                    upstream = (self.native_request or fetch)(
                        url, host, key.get_secret_value(), timeout=feed.timeout,
                        auth_header=ROUTES[native.provider][1], params=params,
                    )
                    observed = self.capture_native(feed, attempt, upstream)
                    batch = normalize_native(native, json.loads(upstream), observed, feed.freshness)
                    raw, issues = batch.normalized, batch.issues
                else:
                    upstream = None
                    raw = self.request(feed.url, feed.host,
                                       feed.token.get_secret_value() if feed.token else None,
                                       timeout=feed.timeout)
                if self.ns == Namespace.REAL and not isinstance(json.loads(raw), dict):
                    raise InputError("P3_SOURCE_SNAPSHOT_TIMESTAMP_REQUIRED")
                report = ingest_payload(self.engine, self.ns, feed.key, raw, feed.mode,
                                        live=self.live, freshness=feed.freshness,
                                        upstream=upstream, native=native)
                if issues is not None:
                    issues.extend(report.get("quarantined", ()))
                    report["native_issues"] = issues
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
                    UPDATE fra.p3_source_attempts SET finished_at=clock_timestamp(),
                        error_code=:err,native_issues=CAST(:issues AS jsonb) WHERE id=:id
                """), dict(id=attempt, err=error,
                           issues=json_text(issues) if issues is not None else None))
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
            if not retryable or not retry_enabled or index:
                raise InputError(error)
        raise AssertionError("bounded source attempts")
