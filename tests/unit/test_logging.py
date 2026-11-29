import json
import logging

from backend.app.config.logging import JsonFormatter


def test_structured_logs_exclude_untrusted_messages_and_exceptions() -> None:
    test_secret = "local-test-secret"
    try:
        raise RuntimeError(test_secret)
    except RuntimeError as exc:
        record = logging.LogRecord(
            "test",
            logging.ERROR,
            __file__,
            1,
            "token=%s",
            (test_secret,),
            (type(exc), exc, exc.__traceback__),
        )

    output = JsonFormatter().format(record)
    data = json.loads(output)
    assert test_secret not in output
    assert data["level"] == "ERROR"
    assert data["event"] == "log"
    assert data["timestamp"].endswith("+00:00")


def test_known_event_does_not_include_extra_fields() -> None:
    record = logging.LogRecord(
        "test", logging.WARNING, __file__, 1, "database_unavailable", (), None
    )
    record.password = "fixture-only-password"
    data = json.loads(JsonFormatter().format(record))
    assert set(data) == {"timestamp", "level", "event"}
    assert data["event"] == "database_unavailable"
