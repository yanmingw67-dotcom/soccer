"""Offline P2 research commands, using separate reader, model and evaluator credentials."""

import argparse
import json
import os
import re
import resource
import sys
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from time import perf_counter
from typing import Any
from uuid import UUID

from pydantic import SecretStr, ValidationError
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from backend.app.config.settings import Settings
from backend.app.db.connection import build_engine
from backend.app.evaluation.research import evaluate
from backend.app.experiments.rolling import run_backtest
from backend.app.features.pit import ALLOWED_MODES, STRICT_POLICY, PitQuery
from backend.app.features.training import PublicationCatalog, freeze_training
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
}


def arguments() -> argparse.Namespace:
    cli = JsonArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    for command in (*LOOKUPS, "model-train", "predict", "evaluate", "backtest", "data-coverage"):
        sub = commands.add_parser(command)
        sub.add_argument("--namespace", choices=(Namespace.REAL, Namespace.TEST), default="REAL")
        if command in {"model-train", "predict", "evaluate", "backtest"}:
            sub.add_argument("--code-commit", required=True)
        if command in {"model-train", "predict", "data-coverage"}:
            sub.add_argument("--competition", default=None if command == "data-coverage" else "epl")
        if command in {"model-train", "predict", "backtest"}:
            sub.add_argument("--receipts", type=Path, required=True)
        if command in {"model-train", "predict"}:
            sub.add_argument("--family", choices=FAMILIES, required=True)
            sub.add_argument("--match-id", type=UUID, required=True)
            sub.add_argument("--cutoff", required=True)
            sub.add_argument("--mode", choices=ALLOWED_MODES, default="HISTORICAL_REPLAY")
            sub.add_argument(
                "--policy", choices=(STRICT_POLICY, POLICY_VERSION), default=STRICT_POLICY
            )
            sub.add_argument("--seed", type=int, default=72189)
        if command in {*LOOKUPS, "evaluate"}:
            sub.add_argument("--id", type=UUID, required=True)
        if command == "evaluate":
            sub.add_argument("--as-of", required=True)
        if command == "backtest":
            sub.add_argument("--manifest", type=Path, required=True)
    return cli.parse_args()


def execute(args: argparse.Namespace, settings: Settings) -> dict[str, Any]:
    ns = Namespace(args.namespace)
    if hasattr(args, "code_commit") and not re.fullmatch("[0-9a-f]{40}", args.code_commit):
        raise InputError("INVALID_CODE_COMMIT")
    with ExitStack() as clean:

        def connect(role: str | None = None) -> Engine:
            selected = settings
            if role is not None:
                password = os.getenv(f"FRA_{role.upper()}_PASSWORD")
                if not password:
                    raise InputError("ROLE_CONFIGURATION_MISSING", role)
                selected = settings.model_copy(
                    update={
                        "db_user": f"fra_{role}",
                        "db_password": SecretStr(password),
                    }
                )
            engine = build_engine(selected)
            clean.callback(engine.dispose)
            return engine

        reader_role = "import" if ns == Namespace.TEST else None
        worker_role = "modeltest" if ns == Namespace.TEST else "model"
        evaluator_role = "modeltest" if ns == Namespace.TEST else "eval"
        if args.command == "evaluate":
            return evaluate(
                connect(evaluator_role),
                ns,
                args.id,
                datetime.fromisoformat(args.as_of),
                args.code_commit,
            )
        if args.command in LOOKUPS:
            return inspect(
                connect(worker_role if ns == Namespace.TEST else None),
                LOOKUPS[args.command],
                ns,
                args.id,
            )
        reader = connect(reader_role)
        if args.command == "data-coverage":
            return data_coverage(reader, ns, args.competition)
        proof = PublicationCatalog.load(args.receipts)
        if args.command == "backtest":
            manifest = json.loads(args.manifest.read_bytes())
            if manifest["namespace"] != ns:
                raise InputError("BACKTEST_NAMESPACE_MISMATCH")
            return run_backtest(
                reader,
                connect(worker_role),
                connect(evaluator_role),
                manifest,
                proof,
                args.code_commit,
            )
        query = PitQuery(
            target_match_id=args.match_id,
            cutoff=args.cutoff,
            mode=args.mode,
            policy_version=args.policy,
            namespace=ns,
        )
        snapshot = freeze_training(reader, query, args.competition, proof)
        return predict(
            connect(worker_role),
            snapshot,
            args.family,
            args.code_commit,
            args.seed,
            train_only=args.command == "model-train",
        )


def main() -> int:
    started = perf_counter()
    try:
        args = arguments()
        output = execute(args, Settings())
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
