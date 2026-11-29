import json
import logging
import re
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

EVENTS = frozenset(
    {
        "api_starting",
        "database_unavailable",
        "migration_running",
        "schema_not_ready",
        "import_finished",
    }
)
COUNT_KEYS = frozenset(
    {"source_rows", "raw_rows", "parsed", "rejected", "duplicate", "created", "existing", "revised"}
)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        # Do not materialize free-form messages, arguments, exceptions or logging extras.
        event = record.msg if isinstance(record.msg, str) and record.msg in EVENTS else "log"
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": logging.getLevelName(record.levelno),
            "event": event,
        }
        if event == "import_finished":
            fields = vars(record)
            raw_id = fields.get("batch_id")
            if isinstance(raw_id, str):
                try:
                    payload["batch_id"] = str(UUID(raw_id))
                except ValueError:
                    pass
            key = fields.get("source_key")
            if isinstance(key, str) and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,79}", key):
                payload["source_key"] = key
            code = fields.get("error_code")
            if isinstance(code, str) and code in {
                "IMPORT_IO_OR_DATABASE",
                "CSV_EMPTY",
                "CSV_HEADER",
                "CSV_ENCODING",
                "CSV_SYNTAX",
                "CSV_ROW_LIMIT",
                "IDENTITY_METADATA_CONFLICT",
                "INVALID_ALIAS_DATES",
                "RAW_HASH_MISMATCH",
            }:
                payload["error_code"] = code
            counts = fields.get("counts")
            if isinstance(counts, dict):
                payload["counts"] = {
                    key: value
                    for key, value in counts.items()
                    if key in COUNT_KEYS and type(value) is int
                }
        return json.dumps(payload)


def configure_logging(level: str) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=level, handlers=[handler], force=True)
