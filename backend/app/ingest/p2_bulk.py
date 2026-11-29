"""Import prepared OpenFootball artifacts after matching their reviewed admission registry."""

import argparse
from datetime import UTC, datetime
from pathlib import Path

from backend.app.config.settings import Settings
from backend.app.db.connection import build_engine
from backend.app.ingest.contracts import InputError, Manifest, Source, json_text
from backend.app.ingest.service import import_csv, register_source
from backend.app.ingest.storage import RawStore, read_file


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args()
    settings = Settings()
    engine = build_engine(settings)
    failure = False
    try:
        register_source(engine, Source.model_validate_json(read_file(args.source)))
        for spec in sorted(args.directory.glob("*.manifest.json")):
            try:
                manifest = Manifest.model_validate_json(read_file(spec))
                upstream = spec.with_name(spec.name.replace(".manifest.json", ".json"))
                result = import_csv(
                    engine,
                    RawStore(settings.raw_root / manifest.dataset_kind.lower()),
                    manifest,
                    read_file(spec.parent / manifest.filename),
                    datetime.now(UTC),
                    upstream=read_file(upstream),
                )
            except InputError as exc:
                result = {"manifest": spec.name, "error_code": exc.code}
                failure = True
            print(json_text(result), flush=True)
    finally:
        engine.dispose()
    return int(failure)


if __name__ == "__main__":
    raise SystemExit(main())
