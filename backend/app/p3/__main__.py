"""P3 operator commands and supervised workers."""

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from typing import Any

import httpx
from apscheduler.schedulers.background import BackgroundScheduler  # type: ignore[import-untyped]
from pydantic import SecretStr, TypeAdapter
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from backend.app.config.settings import SCHEDULE_TIMEZONE, Settings
from backend.app.db.connection import build_engine
from backend.app.db.history import rows
from backend.app.ingest.contracts import InputError, Namespace, json_hash, json_text
from backend.app.ingest.storage import RawStore
from backend.app.p3.agent import provider
from backend.app.p3.config import P3Settings
from backend.app.p3.feeds import Feed, FeedRunner, configured, ingest_payload
from backend.app.p3.jobs import JobSubmission, create_job
from backend.app.p3.live_import import LeagueMap, LiveImporter
from backend.app.p3.read import LINK, LOTTERY_CURRENT
from backend.app.p3.sources import MAX_BODY
from backend.app.p3.worker import AgentWorker, TrustedWorker, lottery_identity, model_rpc


def submit_daily(engine: Engine, config: P3Settings) -> str:
    with engine.connect() as conn:
        point = conn.exec_driver_sql("SELECT clock_timestamp()").scalar_one()
        targets = rows(conn, f"""
            SELECT DISTINCT l.match_id,(o.body->>'kickoff')::timestamptz AS kickoff
            FROM ({LOTTERY_CURRENT}) o {LINK}
            WHERE l.state='MATCHED' AND o.body->>'sale'='OPEN'
            AND o.body->>'status'='SCHEDULED'
            AND ((o.body->>'sales_start') IS NULL OR (o.body->>'sales_start')::timestamptz<=:point)
            AND ((o.body->>'sales_end') IS NULL OR (o.body->>'sales_end')::timestamptz>:point)
            AND (o.body->>'kickoff')::timestamptz >
                :point + (:buffer * interval '1 minute')
            AND (o.body->>'kickoff')::timestamptz <=
                :point + (:window * interval '1 hour')
            ORDER BY l.match_id LIMIT :limit
        """, ns=config.namespace, point=point, buffer=config.buffer_minutes,
            window=config.scheduled_hours_ahead, limit=min(config.queue_limit, 200) + 1)
        targets = [
            target for target in targets
            if lottery_identity(
                conn, config.namespace, target["match_id"], point, target["kickoff"],
            )
        ]
    if len(targets) > min(config.queue_limit, 200):
        raise InputError("P3_DAILY_CAPACITY")
    if not targets:
        raise InputError("P3_NO_ELIGIBLE_LOTTERY")
    key = "daily-" + point.astimezone(SCHEDULE_TIMEZONE).date().isoformat()
    return str(create_job(engine, config, JobSubmission(
        kind="BATCH_RESEARCH", idempotency_key=key,
        match_ids=tuple(row["match_id"] for row in targets),
        ai=config.model_enabled or config.namespace != Namespace.REAL,
    )))


def enqueue_refresh(engine: Engine, config: P3Settings, feed: Feed) -> None:
    slot = int(datetime.now(UTC).timestamp()) // feed.interval
    create_job(engine, config, JobSubmission(
        kind="SOURCE_REFRESH", idempotency_key=f"refresh-{json_hash(feed.key)[:16]}-{slot}",
        ai=False, source=feed.key,
    ))


def run_worker(
    engine: Engine, config: P3Settings, kind: str, live: LiveImporter | None = None,
) -> None:
    timer = BackgroundScheduler(timezone=SCHEDULE_TIMEZONE)
    with engine.connect() as lock:
        if kind == "trusted":
            if not lock.exec_driver_sql("SELECT pg_try_advisory_lock(801110)").scalar_one():
                raise InputError("P3_WORKER_ALREADY_RUNNING")
            feeds = configured(config.feeds_file, config)
            if config.scheduled:
                timer.add_job(
                    submit_daily, "cron", hour=config.scheduled_hour,
                    minute=config.scheduled_minute, args=[engine, config], max_instances=1,
                    coalesce=True, misfire_grace_time=60,
                )
                for feed in feeds:
                    timer.add_job(
                        enqueue_refresh, "interval", seconds=feed.interval,
                        args=[engine, config, feed], max_instances=1, coalesce=True,
                    )
                timer.start()
            worker: TrustedWorker | AgentWorker = TrustedWorker(
                engine, engine, config, lambda request: model_rpc(config, request),
                feeds, FeedRunner(engine, config.namespace, live, config=config),
            )
        else:
            worker = AgentWorker(engine, config)
        pause = Event()
        try:
            while True:
                try:
                    if kind == "trusted":
                        # A lost PostgreSQL session also loses its singleton lock.
                        lock.exec_driver_sql("SELECT 1")
                    worked = worker.process()
                except (SQLAlchemyError, InputError) as error:
                    if kind == "trusted" and isinstance(error, SQLAlchemyError):
                        raise
                    print('{"error_code":"P3_WORKER_RETRY"}', file=sys.stderr, flush=True)
                    worked = False
                if not worked:
                    pause.wait(1)
        finally:
            if timer.running:
                timer.shutdown()
            if kind == "trusted" and not lock.invalidated:
                lock.exec_driver_sql("SELECT pg_advisory_unlock(801110)")


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check-config")
    check.add_argument("component", choices=["feeds", "model"])
    for name in ("trusted", "agent", "daily"):
        sub.add_parser(name)
    for name in ("register", "import", "probe", "disable"):
        command = sub.add_parser(name)
        command.add_argument("source")
        if name == "register":
            command.add_argument("kind", choices=["LOTTERY", "FIXTURE"])
            command.add_argument("permission_ref")
            command.add_argument("--llm-allowed", action="store_true")
        if name == "import":
            command.add_argument("file", type=Path)
            command.add_argument("--mode", choices=["FULL", "DELTA"], default="DELTA")
    return parser.parse_args()


def execute(
    engine: Engine, config: P3Settings, args: argparse.Namespace, live: LiveImporter | None = None,
) -> dict[str, Any]:
    ns = config.namespace
    if args.command in {"trusted", "agent"}:
        run_worker(engine, config, args.command, live)
    if args.command == "daily":
        return {"job_id": submit_daily(engine, config)}
    if args.command == "check-config":
        feeds = configured(config.feeds_file, config)
        runner = FeedRunner(engine, ns, live, config=config)
        checked = []
        for feed in feeds:
            if feed.native:
                runner.native_access(feed.native)
                if feed.native.resource == "fixtures" and (
                    not live or not live.admits_scope(
                        ns, feed.key, feed.native.approval_ref, str(feed.native.league),
                        str(feed.native.season_id or feed.native.season),
                    )
                ):
                    raise InputError("P3_LIVE_IMPORTER_NOT_CONFIGURED")
            checked.append({"key": feed.key,
                            "provider": feed.native.provider if feed.native else "normalized"})
        return {"status": "CONFIGURED", "feeds": checked}
    if args.command == "register":
        if not args.permission_ref.strip() or len(args.permission_ref) > 500:
            raise InputError("P3_SOURCE_UNAUTHORIZED")
        with engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO fra.p3_sources
                (namespace,source,kind,permission_ref,enabled,llm_allowed)
                VALUES (:ns,:source,:kind,:ref,true,:llm)
            """), dict(ns=ns, source=args.source, kind=args.kind,
                       ref=args.permission_ref, llm=args.llm_allowed))
        return {"status": "REGISTERED"}
    if args.command == "disable":
        with engine.begin() as conn:
            conn.execute(text("""
                UPDATE fra.p3_sources SET enabled=false,connected=false
                WHERE namespace=:ns AND source=:source
            """), dict(ns=ns, source=args.source))
        return {"status": "DISABLED"}
    if args.command == "probe":
        feeds = configured(config.feeds_file, config)
        selected = next((f for f in feeds if f.key == args.source), None)
        if selected is None or ns != Namespace.REAL:
            raise InputError("P3_SOURCE_UNAUTHORIZED")
        return FeedRunner(engine, ns, live, config=config).refresh(selected, probe=True)
    with args.file.open("rb") as stream:
        payload = stream.read(MAX_BODY + 1)
    return ingest_payload(engine, ns, args.source, payload, args.mode, live=live)


def live_importer(settings: Settings, config: P3Settings) -> LiveImporter | None:
    from os import environ

    password = environ.get("FRA_P3_LIVE_IMPORT_PASSWORD")
    if not config.live_mappings_file:
        return None
    if not password:
        raise InputError("P3_LIVE_IMPORTER_NOT_CONFIGURED")
    mappings = TypeAdapter(tuple[LeagueMap, ...]).validate_json(
        config.live_mappings_file.read_bytes(),
    )
    scopes = {(m.manifest.dataset_kind, m.manifest.source_key,
               m.manifest.provider_competition, m.manifest.provider_season) for m in mappings}
    if len(scopes) != len(mappings):
        raise InputError("P3_LIVE_SCOPE_DUPLICATE")
    login = settings.model_copy(update={
        "db_user": "fra_import", "db_password": SecretStr(password),
    })
    return LiveImporter(
        build_engine(login), RawStore(settings.raw_root / config.namespace.lower()), mappings,
    )


def main() -> int:
    try:
        args = arguments()
        config = P3Settings()
        settings = Settings()
        if args.command == "check-config" and args.component == "model":
            if settings.db_user != "fra_agent" or config.namespace != Namespace.REAL:
                raise InputError("P3_WORKER_ROLE_MISMATCH")
            service = provider(config)
            print(json_text({"status": "CONFIGURED", "provider": service.name,
                             "model": service.model}))
            return 0
        expected = "fra_agent" if args.command == "agent" else "fra_p3_trusted"
        if settings.db_user != expected:
            raise InputError("P3_WORKER_ROLE_MISMATCH")
        engine = build_engine(settings)
        live = live_importer(settings, config) if expected == "fra_p3_trusted" else None
        try:
            print(json_text(execute(engine, config, args, live)))
        finally:
            if live:
                live.engine.dispose()
            engine.dispose()
    except InputError as error:
        print(json_text({"error_code": error.code}))
        return 2
    except (OSError, ValueError, SQLAlchemyError, httpx.HTTPError):
        print('{"error_code":"P3_CONFIGURATION_IO_OR_DATABASE"}')
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
