"""Run an append-only expanding-window experiment, with evaluation after prediction freeze."""

from collections import defaultdict
from collections.abc import Iterable, Iterator
from datetime import date, datetime
from time import perf_counter
from typing import Any
from uuid import UUID

from sqlalchemy import Engine, text

from backend.app.db.history import one, rows
from backend.app.evaluation.research import evaluate_frozen
from backend.app.experiments.manifest import validate_manifest
from backend.app.experiments.results import summarize
from backend.app.features.pit import PitQuery
from backend.app.features.training import PublicationCatalog, TrainingSnapshot, freeze_training
from backend.app.ingest.contracts import InputError, Namespace, json_hash
from backend.app.modeling.baselines import FAMILIES
from backend.app.prediction.research import environment, predict
from backend.app.registry.research import address, read, write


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


def prepare_backtest(
    reader: Engine,
    manifest: dict[str, Any],
    catalog: PublicationCatalog,
    code_commit: str,
    ns: Namespace,
) -> Iterator[dict[str, Any]]:
    validate_manifest(manifest, ns)
    queue = candidates(reader, manifest)
    if not queue:
        raise InputError("BACKTEST_NO_ARCHIVE_TARGETS")
    started = perf_counter()
    yield {
        "kind": "header",
        "protocol": "p2-r1",
        "manifest": manifest,
        "queue": queue,
        "queue_sha256": json_hash(queue),
        "code_commit": code_commit,
        "catalog_sha256": json_hash(catalog.receipts),
    }
    for item in queue:
        kickoff = item["kickoff_utc"]
        for policy in manifest["policies"]:
            record = dict(item, kind="target", policy=policy)
            if kickoff is None:
                yield dict(record, error_code="PIT_UNKNOWN_KICKOFF")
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
                target = snapshot.envelope.features.target
                if target.schedule.kickoff_utc != kickoff:
                    raise InputError("PIT_ARCHIVE_SCHEDULE_MISMATCH")
                record.update(snapshot=snapshot.content)
            except InputError as error:
                record.update(error_code=error.code)
            yield record
    yield {"kind": "end", "freeze_seconds": perf_counter() - started}


def exchange(
    records: Iterator[dict[str, Any]],
    ns: Namespace,
) -> tuple[dict[str, Any], Iterable[dict[str, Any]]]:
    header = next(records, {})
    if (
        header.get("kind") != "header"
        or header.get("protocol") != "p2-r1"
        or json_hash(header["queue"]) != header["queue_sha256"]
    ):
        raise InputError("BACKTEST_INVALID_EXCHANGE")
    manifest = header["manifest"]
    validate_manifest(manifest, ns)

    def checked_records() -> Iterator[dict[str, Any]]:
        for item in header["queue"]:
            for policy in manifest["policies"]:
                record = next(records, {})
                if (
                    record.get("kind") != "target"
                    or record.get("policy") != policy
                    or any(record.get(key) != value for key, value in item.items())
                ):
                    raise InputError("BACKTEST_EXCHANGE_TARGET_MISMATCH")
                yield record
        trailer = next(records, {})
        if trailer.get("kind") != "end" or next(records, None) is not None:
            raise InputError("BACKTEST_EXCHANGE_TRUNCATED_OR_EXTRA")
        yield trailer

    return header, checked_records()


def predict_backtest(
    worker: Engine,
    records: Iterator[dict[str, Any]],
    ns: Namespace,
) -> Iterator[dict[str, Any]]:
    header, targets = exchange(records, ns)
    yield dict(header, environment=environment())
    started = perf_counter()
    manifest = header["manifest"]
    timings: defaultdict[str, list[float]] = defaultdict(list)
    sample: dict[str, Any] = {}
    # Prevent overlapping prediction jobs on the same registry.
    with worker.connect() as guard:
        if not guard.execute(text("SELECT pg_try_advisory_lock(783942602)")).scalar():
            raise InputError("BACKTEST_WORKER_BUSY")
        try:
            for item in targets:
                if item["kind"] == "end":
                    yield dict(
                        item,
                        prediction_seconds=perf_counter() - started,
                        samples=sample,
                        model_seconds={
                            k: {"n": len(v), "sum": sum(v), "max": max(v)}
                            for k, v in timings.items()
                        },
                    )
                    continue
                item["models"] = {}
                if item.get("error_code"):
                    for family in FAMILIES:
                        item["models"][family] = {"error_code": item["error_code"]}
                    yield item
                    continue
                snapshot = TrainingSnapshot.from_wire(item.pop("snapshot"))
                target = snapshot.envelope.features.target
                if (
                    str(target.match_id) != item["id"]
                    or target.policy != item["policy"]
                    or target.cutoff != datetime.fromisoformat(item["kickoff_utc"])
                    or target.competition != manifest["competition"]
                    or target.season != manifest["season"]
                    or target.namespace != ns
                    or target.mode != manifest["mode"]
                ):
                    raise InputError("BACKTEST_EXCHANGE_SNAPSHOT_MISMATCH")
                audit = snapshot.envelope.audit

                _, snapshot_id = address(
                    "feature_snapshots",
                    ns,
                    {
                        "links": {"match_id": target.match_id, "cutoff": target.cutoff},
                        "payload": snapshot.content,
                    },
                )
                item.update(
                    snapshot_id=str(snapshot_id),
                    observations=len(snapshot.observations()),
                    input_sha256=snapshot.feature_sha256,
                    snapshot_payload_sha256=snapshot.sha256,
                    schedule_ref=str(audit.schedule.version_id),
                    exclusions=audit.visible_exclusions,
                )
                for family in FAMILIES:
                    result: dict[str, Any] = {}
                    item["models"][family] = result
                    try:
                        fitted = predict(
                            worker, snapshot, family, header["code_commit"], manifest["seed"]
                        )
                        timings[f"{item['policy']}/{item['window']}/{family}"].append(
                            fitted.pop("elapsed_seconds")
                        )
                        probabilities = fitted.pop("probabilities")
                        result.update(fitted)
                        if item["policy"] == "p1-strict-v1" and family not in sample:
                            sample[family] = dict(
                                result,
                                match_id=item["id"],
                                cutoff=item["kickoff_utc"],
                                schedule=audit.schedule.model_dump(mode="json"),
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
                            )
                    except InputError as error:
                        result["error_code"] = error.code
                yield item
        finally:
            guard.execute(text("SELECT pg_advisory_unlock(783942602)"))
            guard.commit()


def score_backtest(
    evaluator: Engine,
    records: Iterator[dict[str, Any]],
    ns: Namespace,
) -> dict[str, Any]:
    header, predictions = exchange(records, ns)
    manifest = header["manifest"]
    code_commit = header["code_commit"]
    if ns == Namespace.REAL:
        authoritative_queue = candidates(evaluator, manifest)
        if json_hash(authoritative_queue) != header["queue_sha256"]:
            raise InputError("BACKTEST_EXCHANGE_QUEUE_NOT_AUTHORITATIVE")
    started = perf_counter()
    items = []
    sample = {}
    stage_runtime: dict[str, Any] = {}
    for entry in predictions:
        if entry.pop("kind") == "end":
            stage_runtime = {
                key: entry[key] for key in ("freeze_seconds", "prediction_seconds", "model_seconds")
                if key in entry
            }
        else:
            if set(entry["models"]) != set(FAMILIES):
                raise InputError("BACKTEST_INCOMPLETE_PREDICTIONS")
            items.append(entry)
    frozen_cohort = [{k: v for k, v in item.items() if k != "models"} for item in items]
    content = {
        "manifest": manifest,
        "manifest_sha256": json_hash(manifest),
        "queue_sha256": header["queue_sha256"],
        "frozen_cohort": frozen_cohort,
        "catalog_sha256": header["catalog_sha256"],
        "code_commit": code_commit,
        "environment": header["environment"],
        "protocol": header["protocol"],
        "audit_version": "p3-authoritative-backtest-v1",
    }
    with evaluator.begin() as conn:
        run = write(conn, "backtest_runs", ns, content, state="FROZEN")
        for window in manifest["windows"]:
            write(conn, "backtest_folds", ns, window, run_id=run, fold_key=window["id"])
    for item in items:
        with (
            evaluator.connect().execution_options(isolation_level="REPEATABLE READ") as conn,
            conn.begin(),
        ):
            for family, supplied in item["models"].items():
                prediction_id = supplied.get("prediction_id")
                result: dict[str, Any] = {"error_code": "BACKTEST_PREDICTION_UNAVAILABLE"}
                item["models"][family] = result
                if prediction_id:
                    frozen = read(conn, "predictions", ns, UUID(prediction_id))
                    payload = frozen["content"]["payload"]
                    if (
                        str(frozen["match_id"]) != item["id"]
                        or frozen["family"] != family
                        or str(frozen["snapshot_id"]) != item["snapshot_id"]
                        or frozen["cutoff"] != datetime.fromisoformat(item["kickoff_utc"])
                        or payload["distribution_sha256"] != supplied.get("distribution_sha256")
                        or payload["distribution_sha256"] != json_hash(payload["distribution"])
                    ):
                        raise InputError("BACKTEST_EXCHANGE_PREDICTION_MISMATCH")
                    version = read(conn, "model_versions", ns, frozen["model_id"])
                    model = version["content"]["payload"]
                    snapshot = read(conn, "feature_snapshots", ns, frozen["snapshot_id"])
                    admitted = TrainingSnapshot.from_wire(snapshot["content"]["payload"])
                    target = admitted.envelope.features.target
                    if (
                        target.match_id != frozen["match_id"] or target.namespace != ns
                        or target.cutoff != frozen["cutoff"] or target.policy != item["policy"]
                        or target.season != manifest["season"]
                        or target.competition != manifest["competition"]
                        or target.mode != manifest["mode"]
                        or model["input_sha256"] != admitted.feature_sha256
                        or model["snapshot_payload_sha256"] != admitted.sha256
                    ):
                        raise InputError("BACKTEST_EXCHANGE_SNAPSHOT_MISMATCH")
                    result.clear()
                    result.update({
                        k: model[k] for k in ("effective_family", "parameters_sha256",
                            "fallback", "cold_start")
                    })
                    result.update(
                        prediction_id=prediction_id, snapshot_id=str(frozen["snapshot_id"]),
                        model_id=str(frozen["model_id"]), input_sha256=admitted.feature_sha256,
                        snapshot_payload_sha256=admitted.sha256,
                        distribution_sha256=payload["distribution_sha256"],
                        observations=len(admitted.observations()),
                        team_counts=model["target_team_training_counts"],
                        wdl=payload["distribution"]["derived"]["wdl_home_draw_away"],
                    )
                    item["observations"] = result["observations"]
                    if item["policy"] == "p1-strict-v1" and family not in sample:
                        sample[family] = {
                            "prediction_id": prediction_id, "match_id": str(frozen["match_id"]),
                            "cutoff": item["kickoff_utc"],
                            "distribution_sha256": payload["distribution_sha256"],
                            "schedule": admitted.envelope.audit.schedule.model_dump(mode="json"),
                            "distribution": {key: payload["distribution"][key] for key in
                                ("home_rate", "away_rate", "rho", "tail_mass", "derived")},
                        }
                    try:
                        result.update(
                            evaluate_frozen(
                                conn,
                                ns,
                                frozen,
                                datetime.fromisoformat(manifest["label_as_of"]),
                                code_commit,
                            )
                        )
                    except InputError as error:
                        result["error_code"] = error.code
                write(
                    conn,
                    "backtest_items",
                    ns,
                    {"target": {k: v for k, v in item.items() if k != "models"}, "result": result},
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
    runtime = {**stage_runtime, "evaluation_seconds": after_evaluation - started}
    with evaluator.begin() as conn:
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
