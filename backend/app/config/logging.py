import json
import logging
from datetime import UTC, datetime

EVENTS = frozenset({"api_starting", "database_unavailable", "migration_running"})


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        # Do not materialize free-form messages, arguments, exceptions or logging extras.
        event = record.msg if isinstance(record.msg, str) and record.msg in EVENTS else "log"
        return json.dumps(
            {
                "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
                "level": logging.getLevelName(record.levelno),
                "event": event,
            }
        )


def configure_logging(level: str) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=level, handlers=[handler], force=True)
