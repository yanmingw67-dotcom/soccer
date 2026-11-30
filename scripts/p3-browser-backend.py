"""Run real local API/PG and test-only workers for the browser contract suite."""

import os
import resource
import signal
import sys
from contextlib import ExitStack, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread

import uvicorn
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from test_p2_research import worker_engine
from test_p3 import seed
from test_p3_r1 import cover_conflict

from backend.app.config.settings import Settings
from backend.app.db.connection import build_engine
from backend.app.ingest.contracts import Namespace, json_text
from backend.app.main import create_app
from backend.app.p3.config import P3Settings
from backend.app.p3.predictor import run_models
from backend.app.p3.worker import AgentWorker, TrustedWorker


def main() -> None:
    base = Settings()
    config = P3Settings(
        namespace=Namespace.TEST, web_token=SecretStr(os.environ["FRA_P3_E2E_TOKEN"]),
    )
    importer = build_engine(base.model_copy(update={
        "db_user": "fra_import",
        "db_password": SecretStr(os.environ["FRA_IMPORT_PASSWORD"]),
    }))
    stop = Event()
    with TemporaryDirectory() as raw, ExitStack() as stack:
        scenario, ids, kickoff = seed(importer, Path(raw).resolve())
        trusted = stack.enter_context(worker_engine(base, "p3_trusted"))
        agent = stack.enter_context(worker_engine(base, "agent"))
        model = stack.enter_context(worker_engine(base, "modeltest"))
        cover_conflict(trusted, scenario.data("alpha-beta"))
        prepare = TrustedWorker(trusted, importer, config, lambda req: run_models(model, req))
        research = AgentWorker(agent, config)
        evidence_dir = Path(os.environ["FRA_P3_EVIDENCE_DIR"])
        evidence_dir.mkdir(parents=True, exist_ok=True)
        from backend.app.config.settings import SCHEDULE_TIMEZONE

        (evidence_dir / "browser-fixture.json").write_text(json_text({
            "day": kickoff.astimezone(SCHEDULE_TIMEZONE).date(),
            "targets": ids,
        }))

        def drain() -> None:
            while not stop.is_set():
                try:
                    worked = prepare.process() or research.process()
                except SQLAlchemyError:
                    worked = False
                if not worked:
                    stop.wait(.15)

        worker = Thread(target=drain, name="p3-e2e-queue", daemon=True)
        worker.start()
        try:
            api = uvicorn.Server(uvicorn.Config(
                create_app(base, p3=config, test_history=importer),
                host="127.0.0.1", port=18073, log_level="warning", access_log=False,
            ))
            api.capture_signals = nullcontext
            signal.signal(signal.SIGTERM, lambda *_: setattr(api, "should_exit", True))
            api.run()
        finally:
            stop.set()
            worker.join(12)
            with trusted.connect() as conn:
                result = conn.execute(text("""
                    SELECT r.item_id,r.match_id,r.cutoff,r.created_at,r.sha256,
                       r.body->>'status' AS status,
                       r.body->'predictions'->'B0'->>'distribution_sha256' AS b0,
                       r.body->'predictions'->'B1'->>'distribution_sha256' AS b1,
                       r.body->'predictions'->'B2'->>'distribution_sha256' AS b2,
                       (SELECT count(*) FROM fra.p3_attempts a WHERE a.item_id=r.item_id) AS calls,
                       (SELECT count(*) FROM fra.p3_checkpoints c WHERE c.item_id=r.item_id)
                           AS checkpoints,
                       (SELECT COALESCE(sum(a.elapsed_ms),0) FROM fra.p3_attempts a
                           WHERE a.item_id=r.item_id) AS provider_elapsed_ms
                    FROM fra.p3_reports r WHERE r.match_id=ANY(:ids) ORDER BY r.created_at,r.item_id
                """), {"ids": ids})
                (evidence_dir / "test-runs.jsonl").write_text("".join(
                    json_text({"namespace": "TEST", **dict(row)}) + "\n"
                    for row in result.mappings()
                ))
                examples = conn.execute(text("""
                    SELECT body->'claims' AS claims, body->'evidence' AS evidence,
                           body->>'status' AS status, cutoff, match_id, sha256
                    FROM fra.p3_reports WHERE match_id=:id AND body->>'status'='COMPLETE'
                    ORDER BY created_at LIMIT 1
                """), {"id": ids[0]}).mappings().one_or_none()
                if examples:
                    (evidence_dir / "analysis-example.json").write_text(json_text({
                        "namespace": "TEST", "provider": "FAKE", **examples,
                    }) + "\n")
                metrics = conn.exec_driver_sql("""
                    SELECT pg_database_size(current_database()) AS database_bytes,
                        current_setting('server_version') AS postgres
                """).mappings().one()
                peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                (evidence_dir / "test-process.json").write_text(json_text({
                    **metrics, "platform": sys.platform,
                    "process_peak_rss_kib": peak // 1024 if sys.platform == "darwin" else peak,
                }) + "\n")
    importer.dispose()


if __name__ == "__main__":
    main()
