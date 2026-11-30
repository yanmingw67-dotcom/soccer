"""P3 operator commands and supervised workers."""

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from typing import Any

import httpx
from apscheduler.schedulers.background import BackgroundScheduler  # type: ignore[import-untyped]
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from backend.app.config.settings import SCHEDULE_TIMEZONE, Settings
from backend.app.db.connection import build_engine
from backend.app.db.history import one, rows
from backend.app.ingest.contracts import InputError, Namespace, json_text
from backend.app.p3.config import P3Settings
from backend.app.p3.jobs import JobSubmission, create_job
from backend.app.p3.read import LINK, LOTTERY_LATEST
from backend.app.p3.sources import MAX_BODY, fetch, store
from backend.app.p3.worker import AgentWorker, TrustedWorker, model_rpc


def submit_daily(engine: Engine, config: P3Settings) -> str:
    with engine.connect() as conn:
        point = conn.exec_driver_sql("SELECT clock_timestamp()").scalar_one()
        targets = rows(conn, f"""
            SELECT DISTINCT l.match_id FROM ({LOTTERY_LATEST}) o {LINK}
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


def enqueue_refresh(engine: Engine, config: P3Settings) -> None:
    slot = int(datetime.now(UTC).timestamp()) // config.source_min_interval
    create_job(engine, config, JobSubmission(
        kind="SOURCE_REFRESH", idempotency_key=f"refresh-{slot}", ai=False,
    ))


def run_worker(engine: Engine, config: P3Settings, kind: str) -> None:
    timer = BackgroundScheduler(timezone=SCHEDULE_TIMEZONE)
    with engine.connect() as lock:
        if kind == "trusted":
            if not lock.exec_driver_sql("SELECT pg_try_advisory_lock(801110)").scalar_one():
                raise InputError("P3_WORKER_ALREADY_RUNNING")
            if config.scheduled:
                timer.add_job(
                    submit_daily, "cron", hour=config.scheduled_hour,
                    minute=config.scheduled_minute, args=[engine, config], max_instances=1,
                    coalesce=True, misfire_grace_time=60,
                )
                if config.source_refresh_enabled:
                    timer.add_job(
                        enqueue_refresh, "interval", seconds=config.source_min_interval,
                        args=[engine, config], max_instances=1, coalesce=True,
                    )
                timer.start()
            worker: TrustedWorker | AgentWorker = TrustedWorker(
                engine, engine, config, lambda request: model_rpc(config, request),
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
    return parser.parse_args()


def execute(engine: Engine, config: P3Settings, args: argparse.Namespace) -> dict[str, Any]:
    ns = config.namespace
    if args.command in {"trusted", "agent"}:
        run_worker(engine, config, args.command)
    if args.command == "daily":
        return {"job_id": submit_daily(engine, config)}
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
    with engine.begin() as conn:
        ready = one(conn, """
            SELECT source FROM fra.p3_sources WHERE namespace=:ns AND source=:source
              AND enabled AND permission_ref<>''
        """, ns=ns, source=args.source)
        if ready is None:
            raise InputError("P3_SOURCE_UNAUTHORIZED")
        if args.command == "probe":
            if (
                args.source != config.source_key or not config.source_refresh_enabled
                or ns != Namespace.REAL or not config.source_url
            ):
                raise InputError("P3_SOURCE_UNAUTHORIZED")
            token = config.source_token
            payload = fetch(config.source_url, config.source_host,
                            token.get_secret_value() if token else None)
        else:
            with args.file.open("rb") as stream:
                payload = stream.read(MAX_BODY + 1)
        count = store(conn, ns, args.source, payload)
        if args.command == "probe":
            conn.execute(text("""
                UPDATE fra.p3_sources SET connected=true WHERE namespace=:ns AND source=:source
            """), dict(ns=ns, source=args.source))
        return {"observations": count, "namespace": ns}


def main() -> int:
    try:
        args = arguments()
        settings = Settings()
        expected = "fra_agent" if args.command == "agent" else "fra_p3_trusted"
        if settings.db_user != expected:
            raise InputError("P3_WORKER_ROLE_MISMATCH")
        engine = build_engine(settings)
        try:
            print(json_text(execute(engine, P3Settings(), args)))
        finally:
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
