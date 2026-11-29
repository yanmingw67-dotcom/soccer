import argparse
import resource
import sys
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import Any, Never
from uuid import UUID
from zoneinfo import ZoneInfoNotFoundError

from pydantic import ValidationError
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from backend.app.config.logging import configure_logging
from backend.app.config.settings import Settings
from backend.app.db.connection import build_engine
from backend.app.db.history_read import inspect_match, listing
from backend.app.features.pit import ALLOWED_MODES, PitQuery, inspect_pit
from backend.app.ingest.contracts import InputError, Manifest, Namespace, Source, json_text
from backend.app.ingest.csv_adapter import stamp
from backend.app.ingest.evidence import EvidencePacket, supplement
from backend.app.ingest.evidence_read import coverage, inspect_evidence
from backend.app.ingest.service import import_csv, register_source
from backend.app.ingest.storage import RawStore, read_file


class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        self.exit(2, '{"error_code":"INVALID_ARGUMENTS"}\n')


def arguments() -> argparse.Namespace:
    cli = JsonArgumentParser(description="FRA P1 offline historical data")
    commands = cli.add_subparsers(dest="command", required=True)
    source = commands.add_parser("source-register")
    source.add_argument("--source", type=Path, required=True)
    evidence = commands.add_parser("evidence-import")
    evidence.add_argument("--packet", required=True, type=Path)
    cli_import = commands.add_parser("import")
    cli_import.add_argument("--manifest", type=Path, required=True)
    cli_import.add_argument("--file", type=Path, required=True)
    cli_import.add_argument("--upstream", type=Path)
    cli_import.add_argument("--observed-at")
    cli_import.add_argument("--fetched-at")
    for name in (
        "source-inspect",
        "quality-report",
        "match-inspect",
        "pit-inspect",
        "raw-verify",
        "evidence-coverage",
        "evidence-inspect",
    ):
        sub = commands.add_parser(name)
        sub.add_argument("--namespace", choices=list(Namespace), default=Namespace.REAL)
        if name == "evidence-coverage":
            sub.add_argument("--competition", default="epl")
        if name in {"match-inspect", "pit-inspect", "evidence-inspect"}:
            sub.add_argument("--match-id", required=True, type=UUID)
        if name in {"source-inspect", "quality-report"}:
            sub.add_argument("--source-key")
            sub.add_argument("--limit", type=int, default=50)
            sub.add_argument("--offset", type=int, default=0)
        if name == "pit-inspect":
            sub.add_argument("--cutoff", required=True)
            sub.add_argument("--mode", choices=ALLOWED_MODES, default="HISTORICAL_REPLAY")
            sub.add_argument(
                "--policy-version", choices=("p1-v1", "p1-strict-v1"), default="p1-strict-v1"
            )
            sub.add_argument("--competition")
            sub.add_argument("--team-id", type=UUID)
            sub.add_argument("--last-n", type=int, default=5)
        if name == "raw-verify":
            sub.add_argument("--sha", required=True)
    return cli.parse_args()


def execute(engine: Engine, settings: Settings, args: argparse.Namespace) -> dict[str, Any]:
    if args.command == "source-register":
        return {
            "source_id": register_source(engine, Source.model_validate_json(read_file(args.source)))
        }
    if args.command == "evidence-import":
        return supplement(engine, EvidencePacket.model_validate_json(read_file(args.packet)))
    if args.command == "import":
        manifest = Manifest.model_validate_json(read_file(args.manifest))
        store = RawStore(settings.raw_root / manifest.dataset_kind.lower())
        seen = stamp(args.observed_at or "") or datetime.now(UTC)
        return import_csv(
            engine,
            store,
            manifest,
            read_file(args.file),
            seen,
            fetched_at=stamp(args.fetched_at or ""),
            upstream=read_file(args.upstream) if args.upstream else None,
        )
    namespace = Namespace(args.namespace)
    if args.command == "evidence-coverage":
        return coverage(engine, namespace, args.competition)
    if args.command == "evidence-inspect":
        return inspect_evidence(engine, namespace, args.match_id)
    if args.command == "raw-verify":
        content = RawStore(settings.raw_root / namespace.lower()).get(args.sha)
        return {"namespace": namespace, "sha256": args.sha, "byte_size": len(content)}
    if args.command == "match-inspect":
        return inspect_match(engine, args.match_id, namespace)
    if args.command == "pit-inspect":
        cutoff = stamp(args.cutoff)
        if cutoff is None:
            raise InputError("INVALID_TIMESTAMP")
        return inspect_pit(
            engine,
            PitQuery(
                target_match_id=args.match_id,
                cutoff=cutoff,
                mode=args.mode,
                policy_version=args.policy_version,
                namespace=namespace,
                competition_key=args.competition,
                team_id=args.team_id,
                last_n=args.last_n,
            ),
        )
    return listing(
        engine,
        "sources" if args.command == "source-inspect" else "quality",
        namespace,
        args.limit,
        args.offset,
        source=args.source_key,
    )


def main() -> int:
    args = arguments()
    started = perf_counter()
    try:
        settings = Settings()
        configure_logging(settings.log_level)
        engine = build_engine(settings)
        try:
            output = execute(engine, settings, args)
            if args.command in {"import", "pit-inspect"}:
                memory = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                output["runtime"] = {
                    "elapsed_seconds": round(perf_counter() - started, 6),
                    "peak_process_rss_kib": memory // 1024 if sys.platform == "darwin" else memory,
                }
            print(json_text(output))
        finally:
            engine.dispose()
    except InputError as exc:
        print(json_text({"error_code": exc.code, "fields": exc.fields}))
        return 2
    except (ValidationError, ZoneInfoNotFoundError):
        print('{"error_code":"INVALID_CONFIGURATION_OR_MANIFEST"}')
        return 2
    except (SQLAlchemyError, OSError):
        print('{"error_code":"IO_OR_DATABASE"}')
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
