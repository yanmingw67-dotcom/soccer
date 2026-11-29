import json
import logging
from datetime import UTC, date, datetime, time
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.app.config.logging import JsonFormatter
from backend.app.features.pit import PitQuery
from backend.app.ingest.contracts import InputError, conservative_bound, local_clock
from backend.app.ingest.storage import RawStore


@pytest.mark.parametrize("day", [date(2024, 3, 31), date(2024, 10, 27)])
def test_D08_unknown_dst_fold_or_gap_is_rejected(day: date) -> None:
    with pytest.raises(InputError, match="DST_UNRESOLVED"):
        local_clock(day, time(1, 30), "Europe/London")


def test_D08_utc_shanghai_and_conservative_bound_across_dst() -> None:
    instant = local_clock(date(2024, 8, 17), time(20), "Europe/London")
    assert instant == datetime(2024, 8, 17, 19, tzinfo=UTC)
    q = PitQuery.model_validate({"target_match_id": uuid4(), "cutoff": "2024-08-18T03:00:00+08:00"})
    assert q.cutoff == instant
    assert conservative_bound(date(2024, 3, 30), "Europe/London") == datetime(
        2024, 3, 31, 23, tzinfo=UTC
    )
    assert conservative_bound(date(2024, 10, 26), "Europe/London") == datetime(
        2024, 10, 28, tzinfo=UTC
    )
    with pytest.raises(ValidationError, match="NAIVE_TIME"):
        PitQuery.model_validate({"target_match_id": uuid4(), "cutoff": "2024-08-18T03:00:00"})


def test_D09_raw_hash_and_symlink_path_rejected(tmp_path: Path) -> None:
    physical = tmp_path.resolve()
    store = RawStore(physical / "raw")
    original = b"synthetic proof"
    key = store.put(original)
    assert store.put(original) == key and store.get(key) == original
    infile = physical / "raw" / key
    infile.chmod(0o600)
    infile.write_bytes(b"tampered")
    with pytest.raises(InputError, match="RAW_HASH_MISMATCH"):
        store.put(original)
    with pytest.raises(InputError, match="STORAGE_KEY"):
        store.get("../not-a-hash")
    (physical / "link").symlink_to(physical / "raw", target_is_directory=True)
    with pytest.raises(OSError):
        RawStore(physical / "link").put(original)
    infile.unlink()
    (physical / "target").write_bytes(original)
    infile.symlink_to(physical / "target")
    with pytest.raises(OSError):
        store.get(key)


def test_OPS02_allowlisted_import_log_fields_only() -> None:
    record = logging.LogRecord("test", logging.INFO, __file__, 1, "import_finished", (), None)
    batch_id = str(uuid4())
    record.batch_id = batch_id
    record.source_key = "fixture-test"
    record.error_code = "CSV_HEADER"
    record.counts = {"raw_rows": 17, "created": "fixture-private", "nonstandard": 99}
    record.bad = "fixture-private"
    output = JsonFormatter().format(record)
    data = json.loads(output)
    assert data["batch_id"] == batch_id and data["source_key"] == "fixture-test"
    assert data["error_code"] == "CSV_HEADER" and data["counts"] == {"raw_rows": 17}
    assert "fixture-private" not in output and "nonstandard" not in data["counts"]
