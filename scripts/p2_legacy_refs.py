"""Verify frozen P1 inputs and their RAW source bytes on the upgraded physical database."""

import json
from pathlib import Path
from uuid import UUID

from backend.app.config.settings import Settings
from backend.app.db.connection import build_engine
from backend.app.features.pit import read_input_refs
from backend.app.ingest.contracts import Namespace, digest, json_hash, json_text
from backend.app.ingest.storage import RawStore


def main() -> None:
    settings = Settings()
    engine = build_engine(settings)
    store = RawStore(settings.raw_root / "real")
    try:
        for season in ("2023-24", "2024-25"):
            old = json.loads(Path(f"/input/r1/{season}.old-probe-rerun.json").read_bytes())
            refs = tuple(UUID(row["id"]) for row in old["results"])
            retrieved = read_input_refs(engine, Namespace.REAL, refs)
            assert digest(json_text(old["results"]).encode()) == json_hash(retrieved)
            manifest = json.loads(Path(f"/input/{season}.manifest.json").read_bytes())
            hashes = [manifest[k] for k in ("csv_sha256", "upstream_sha256")]
            for checksum in hashes:
                assert digest(store.get(checksum)) == checksum
            print(json_text({
                "season": season, "old_snapshot_sha256": old["input_sha256"],
                "input_refs_matched": len(refs), "projection_sha256": json_hash(retrieved),
                "raw_verified": hashes,
            }))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
