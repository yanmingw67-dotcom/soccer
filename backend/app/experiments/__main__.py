"""Offline research stages. Reader, predictor and evaluator use disjoint logins."""

import argparse
import json
import re
import resource
import sys
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from time import perf_counter
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from backend.app.config.settings import Settings
from backend.app.db.connection import build_engine
from backend.app.evaluation.research import evaluate
from backend.app.experiments.rolling import predict_backtest, prepare_backtest, score_backtest
from backend.app.features.pit import ALLOWED_MODES, STRICT_POLICY, PitQuery
from backend.app.features.training import PublicationCatalog, TrainingSnapshot, freeze_training
from backend.app.ingest.__main__ import JsonArgumentParser
from backend.app.ingest.contracts import POLICY_VERSION, InputError, Namespace, json_text
from backend.app.ingest.p2_coverage import data_coverage
from backend.app.modeling.baselines import FAMILIES
from backend.app.prediction.research import predict
from backend.app.registry.research import Table, inspect

LOOKUPS: dict[str, Table] = {
    "prediction-inspect": "predictions",
    "model-inspect": "model_versions",
    "snapshot-inspect": "feature_snapshots",
    "backtest-inspect": "backtest_runs",
    "backtest-result-inspect": "backtest_results",
    "evaluation-inspect": "evaluations",
}
READER = {*LOOKUPS, "data-coverage", "prepare", "backtest-prepare"}
MODEL = {"model-train", "predict", "backtest-predict"}
EVALUATOR = {"evaluate", "backtest-score"}


def arguments() -> argparse.Namespace:
    cli = JsonArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    for command in sorted(READER | MODEL | EVALUATOR):
        sub = commands.add_parser(command)
        sub.add_argument("--namespace", choices=(Namespace.REAL, Namespace.TEST), default="REAL")
        if command in {"model-train", "predict", "evaluate", "backtest-prepare"}:
            sub.add_argument("--code-commit", required=True)
        if command in {"prepare", "data-coverage"}:
            sub.add_argument("--competition", default=None if command == "data-coverage" else "epl")
        if command in {"prepare", "backtest-prepare"}:
            sub.add_argument("--receipts", type=Path, required=True)
        if command in {"model-train", "predict"}:
            sub.add_argument("--family", choices=FAMILIES, required=True)
            sub.add_argument("--seed", type=int, default=72189)
        if command == "prepare":
            sub.add_argument("--match-id", type=UUID, required=True)
            sub.add_argument("--cutoff", required=True)
            sub.add_argument("--mode", choices=ALLOWED_MODES, default="HISTORICAL_REPLAY")
            sub.add_argument(
                "--policy", choices=(STRICT_POLICY, POLICY_VERSION), default=STRICT_POLICY
            )
        if command in {*LOOKUPS, "evaluate"}:
            sub.add_argument("--id", type=UUID, required=True)
        if command == "evaluate":
            sub.add_argument("--as-of", required=True)
        if command == "backtest-prepare":
            sub.add_argument("--manifest", type=Path, required=True)
    return cli.parse_args()


def records() -> Iterator[dict[str, Any]]:
    for line in sys.stdin:
        yield dict(json.loads(line))


def execute(args: argparse.Namespace, settings: Settings) -> dict[str, Any] | None:
    ns = Namespace(args.namespace)
    command = args.command
    if hasattr(args, "code_commit") and not re.fullmatch("[0-9a-f]{40}", args.code_commit):
        raise InputError("INVALID_CODE_COMMIT")
    if ns == Namespace.TEST:
        role = (
            "fra_import"
            if command in {"prepare", "backtest-prepare", "data-coverage"}
            else ("fra_modeltest")
        )
    else:
        role = "fra_api" if command in READER else "fra_model" if command in MODEL else "fra_eval"
    if settings.db_user != role:
        raise InputError("RESEARCH_ROLE_MISMATCH")
    engine = build_engine(settings)
    try:
        if command == "evaluate":
            return evaluate(
                engine, ns, args.id, datetime.fromisoformat(args.as_of), args.code_commit
            )
        if command in LOOKUPS:
            return inspect(engine, LOOKUPS[command], ns, args.id)
        if command == "data-coverage":
            return data_coverage(engine, ns, args.competition)
        if command == "backtest-score":
            return score_backtest(engine, records(), ns)
        if command == "backtest-predict":
            for entry in predict_backtest(engine, records(), ns):
                print(json_text(entry))
            return None
        if command in {"model-train", "predict"}:
            snapshot = TrainingSnapshot.from_wire(json.load(sys.stdin))
            if snapshot.envelope.features.target.namespace != ns:
                raise InputError("PREDICTION_NAMESPACE_MISMATCH")
            return predict(
                engine,
                snapshot,
                args.family,
                args.code_commit,
                args.seed,
                train_only=command == "model-train",
            )
        proof = PublicationCatalog.load(args.receipts)
        if command == "backtest-prepare":
            manifest = json.loads(args.manifest.read_bytes())
            for entry in prepare_backtest(engine, manifest, proof, args.code_commit, ns):
                print(json_text(entry))
            return None
        query = PitQuery(
            target_match_id=args.match_id,
            cutoff=args.cutoff,
            mode=args.mode,
            policy_version=args.policy,
            namespace=ns,
        )
        print(json_text(freeze_training(engine, query, args.competition, proof).content))
        return None
    finally:
        engine.dispose()


def main() -> int:
    started = perf_counter()
    try:
        args = arguments()
        output = execute(args, Settings())
        if output is not None:
            peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            output["process"] = {
                "elapsed_seconds": perf_counter() - started,
                "peak_rss_kib": peak // 1024 if sys.platform == "darwin" else peak,
            }
            print(json_text(output))
    except InputError as error:
        print(json_text({"error_code": error.code, "fields": error.fields}))
        return 2
    except (ValidationError, KeyError, ValueError, TypeError):
        print('{"error_code":"INVALID_CONFIGURATION_OR_MANIFEST"}')
        return 2
    except (SQLAlchemyError, OSError):
        print('{"error_code":"IO_OR_DATABASE"}')
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
