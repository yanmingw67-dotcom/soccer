"""Run an append-only expanding-window experiment, with evaluation after prediction freeze."""

from collections import defaultdict
from datetime import date, datetime
from time import perf_counter
from typing import Any
from uuid import UUID

from sqlalchemy import Engine, text

from backend.app.db.history import one, rows
from backend.app.evaluation.research import evaluate
from backend.app.experiments.results import summarize
from backend.app.features.pit import PitQuery
from backend.app.features.training import PublicationCatalog, TrainingSnapshot, freeze_training
from backend.app.ingest.contracts import InputError, Namespace, json_hash, json_text
from backend.app.modeling.baselines import CONFIG, FAMILIES, VERSION
from backend.app.prediction.research import environment, predict
from backend.app.registry.research import read, write


def candidates(reader: Engine, manifest: dict[str, Any]) -> list[dict[str, Any]]:
    with reader.connect() as conn:
        archive = rows(
            conn,
            """
            SELECT m.id, v.kickoff_utc, v.local_date, v.id AS archive_schedule_id
            FROM fra.matches m
            JOIN fra.competitions c ON (c.namespace,c.id)=(m.namespace,m.competition_id)
            JOIN fra.seasons s ON (s.namespace,s.id)=(m.namespace,m.season_id)
            JOIN LATERAL (
                SELECT id,kickoff_utc,local_date FROM fra.match_revisions r
                WHERE (r.namespace,r.match_id)=(m.namespace,m.id) AND r.observed_at<=:as_of
                ORDER BY revision DESC LIMIT 1
            ) v ON true
            WHERE m.namespace=:ns AND c.competition_key=:competition AND s.season_key=:season
            ORDER BY v.local_date,v.kickoff_utc,m.id
        """,
            as_of=datetime.fromisoformat(manifest["label_as_of"]),
            ns=manifest["namespace"],
            competition=manifest["competition"],
            season=manifest["season"],
        )
    result = []
    for window in manifest["windows"]:
        start, end = (date.fromisoformat(window[k]) for k in ("start", "end"))
        for row in archive:
            if not start <= row["local_date"] <= end:
                continue
            item = dict(row)
            item["window"] = window["id"]
            year, week, _ = item["local_date"].isocalendar()
            result.append(dict(item, iso_week=f"{year}-W{week:02d}"))
    return result


def freeze_cohort(
    reader: Engine,
    worker: Engine,
    manifest: dict[str, Any],
    catalog: PublicationCatalog,
    code_commit: str,
) -> tuple[UUID, dict[str, Any]]:
    queue = candidates(reader, manifest)
    if not queue:
        raise InputError("BACKTEST_NO_ARCHIVE_TARGETS")
    ns = Namespace(manifest["namespace"])
    frozen = []
    for item in queue:
        kickoff = item["kickoff_utc"]
        for policy in manifest["policies"]:
            record = dict(item, policy=policy)
            frozen.append(record)
            if kickoff is None:
                record.update(error_code="PIT_UNKNOWN_KICKOFF")
                continue
            try:
                query = PitQuery(
                    target_match_id=item["id"],
                    cutoff=kickoff,
                    policy_version=policy,
                    mode=manifest["mode"],
                    namespace=ns,
                )
                snapshot = freeze_training(reader, query, manifest["competition"], catalog)
                schedule = snapshot.content["target"]["schedule"]
                if datetime.fromisoformat(schedule["kickoff_utc"]) != kickoff:
                    raise InputError("PIT_ARCHIVE_SCHEDULE_MISMATCH")
                with worker.begin() as conn:
                    identifier = write(
                        conn,
                        "feature_snapshots",
                        ns,
                        snapshot.content,
                        match_id=item["id"],
                        cutoff=kickoff,
                    )
                record.update(
                    snapshot_id=identifier,
                    observations=len(snapshot.observations()),
                    input_sha256=snapshot.sha256,
                    schedule_ref=schedule["id"],
                )
            except InputError as error:
                record.update(error_code=error.code)
    content = {
        "manifest": manifest,
        "manifest_sha256": json_hash(manifest),
        "queue_sha256": json_hash(queue),
        "frozen_cohort": frozen,
        "catalog_sha256": json_hash(catalog.receipts),
        "code_commit": code_commit,
        "environment": environment(),
    }
    with worker.begin() as conn:
        run = write(conn, "backtest_runs", ns, content, state="FROZEN")
        for window in manifest["windows"]:
            write(conn, "backtest_folds", ns, window, run_id=run, fold_key=window["id"])
        return run, read(conn, "backtest_runs", ns, run)["content"]["payload"]


def run_backtest(
    reader: Engine,
    worker: Engine,
    evaluator: Engine,
    manifest: dict[str, Any],
    catalog: PublicationCatalog,
    code_commit: str,
) -> dict[str, Any]:
    if (
        manifest["configuration"] != CONFIG
        or manifest["parameter_version"] != VERSION
        or tuple(manifest["families"]) != FAMILIES
    ):
        raise InputError("BACKTEST_CONFIG_NOT_PREREGISTERED")
    with worker.connect() as guard:
        locked = guard.execute(text("SELECT pg_try_advisory_lock(783942602)")).scalar()
        if not locked:
            raise InputError("BACKTEST_WORKER_BUSY")
        try:
            return run_frozen(reader, worker, evaluator, manifest, catalog, code_commit)
        finally:
            guard.execute(text("SELECT pg_advisory_unlock(783942602)"))
            guard.commit()


def run_frozen(
    reader: Engine,
    worker: Engine,
    evaluator: Engine,
    manifest: dict[str, Any],
    catalog: PublicationCatalog,
    code_commit: str,
) -> dict[str, Any]:
    started = perf_counter()
    ns = Namespace(manifest["namespace"])
    run, content = freeze_cohort(reader, worker, manifest, catalog, code_commit)
    after_freeze = perf_counter()
    timings: defaultdict[str, list[float]] = defaultdict(list)
    items = content["frozen_cohort"]
    sample = {}
    for item in items:
        item["models"] = {}
        for family in FAMILIES:
            result: dict[str, Any] = {}
            item["models"][family] = result
            if item.get("error_code"):
                result["error_code"] = item["error_code"]
                continue
            try:
                with worker.connect() as conn:
                    stored = read(conn, "feature_snapshots", ns, UUID(item["snapshot_id"]))
                snapshot = TrainingSnapshot(json_text(stored["content"]["payload"]))
                fitted = predict(worker, snapshot, family, code_commit, manifest["seed"])
                timings[f"{item['policy']}/{item['window']}/{family}"].append(
                    fitted.pop("elapsed_seconds")
                )
                probabilities = fitted.pop("probabilities")
                result.update(fitted)
                result["wdl"] = probabilities["derived"]["wdl_home_draw_away"]
                if item["policy"] == "p1-strict-v1" and family not in sample:
                    sample[family] = dict(
                        result,
                        match_id=item["id"],
                        cutoff=item["kickoff_utc"],
                        schedule_ref=item["schedule_ref"],
                        target_publication_receipt=snapshot.content["target_publication_receipt"],
                        distribution={
                            key: probabilities[key]
                            for key in (
                                "home_rate",
                                "away_rate",
                                "rho",
                                "tail_mass",
                                "derived",
                            )
                        },
                        example_training_revision=snapshot.content["training_results"][-1]
                        if snapshot.observations()
                        else None,
                    )
            except InputError as exc:
                result["error_code"] = exc.code
    after_predictions = perf_counter()
    for item in items:
        for family, result in item["models"].items():
            if prediction_id := result.get("prediction_id"):
                try:
                    result.update(
                        evaluate(
                            evaluator,
                            ns,
                            UUID(prediction_id),
                            datetime.fromisoformat(manifest["label_as_of"]),
                            code_commit,
                        )
                    )
                except InputError as exc:
                    result["error_code"] = exc.code
            with worker.begin() as conn:
                write(
                    conn,
                    "backtest_items",
                    ns,
                    {
                        "target": {k: v for k, v in item.items() if k != "models"},
                        "result": result,
                    },
                    run_id=run,
                    fold_key=item["window"],
                    match_id=UUID(item["id"]),
                    policy=item["policy"],
                    family=family,
                    prediction_id=prediction_id,
                    evaluation_id=result.get("evaluation_id"),
                )
    after_evaluation = perf_counter()
    groups = {}
    spec, seed = manifest["bootstrap"], manifest["seed"]
    for policy in manifest["policies"]:
        cohort = [i for i in items if i["policy"] == policy]
        groups[policy] = {
            "overall": summarize(cohort, spec, seed),
            "windows": {
                window["id"]: summarize(
                    [i for i in cohort if i["window"] == window["id"]],
                    spec,
                    seed,
                )
                for window in manifest["windows"]
            },
            "training_availability": {
                key: summarize([i for i in cohort if pred(i)], spec, seed)
                for key, pred in (
                    ("unavailable", lambda i: not i.get("snapshot_id")),
                    ("under_500", lambda i: i.get("snapshot_id") and i["observations"] < 500),
                    ("at_least_500", lambda i: i.get("snapshot_id") and i["observations"] >= 500),
                )
            },
        }
    audit = {
        "status": "OBSERVED_RESEARCH",
        "formal_winner_validation": "BLOCKED",
        "run_id": str(run),
        "queue_sha256": content["queue_sha256"],
        "manifest_sha256": content["manifest_sha256"],
        "code_commit": code_commit,
        "environment": content["environment"],
        "policies": groups,
        "items": items,
        "samples": sample,
    }
    runtime = {
        "freeze_seconds": after_freeze - started,
        "prediction_seconds": after_predictions - after_freeze,
        "evaluation_seconds": after_evaluation - after_predictions,
        "model_seconds": {
            k: {"n": len(v), "sum": sum(v), "max": max(v)} for k, v in timings.items()
        },
    }
    with worker.begin() as conn:
        prior = one(
            conn,
            "SELECT id FROM fra.backtest_results WHERE namespace=:ns AND run_id=:run",
            ns=ns,
            run=run,
        )
        if prior:
            result = read(conn, "backtest_results", ns, prior["id"])["content"]["payload"]
            if json_hash(result["audit"]) != json_hash(audit):
                raise InputError("BACKTEST_REPRODUCTION_MISMATCH")
        else:
            write(
                conn, "backtest_results", ns, {"audit": audit, "first_runtime": runtime}, run_id=run
            )
    return dict(audit, runtime=runtime)
