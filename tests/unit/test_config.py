import os
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from backend.app.config.settings import SCHEDULE_TIMEZONE, Settings
from backend.app.main import create_app


@pytest.fixture(autouse=True)
def isolate_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in os.environ:
        if name.upper().startswith("FRA_"):
            monkeypatch.delenv(name)


def test_missing_database_configuration_prevents_startup() -> None:
    with pytest.raises(ValidationError) as caught:
        create_app()

    assert {item["loc"] for item in caught.value.errors()} == {
        ("db_host",),
        ("db_name",),
        ("db_user",),
        ("db_password",),
    }


@pytest.mark.parametrize("password", ["", "test-only:@/% passed as a value"])
def test_password_validation_and_safe_display(
    monkeypatch: pytest.MonkeyPatch, password: str
) -> None:
    monkeypatch.setenv("FRA_DB_HOST", "localhost")
    monkeypatch.setenv("FRA_DB_NAME", "fra")
    monkeypatch.setenv("FRA_DB_USER", "fra_api")
    monkeypatch.setenv("FRA_DB_PASSWORD", password)
    if not password:
        with pytest.raises(ValidationError, match="db_password"):
            Settings()
        return

    settings = Settings()
    assert settings.database_url.password == password
    assert password not in str(settings.database_url)
    assert password not in repr(settings)
    monkeypatch.setenv("FRA_DB_PORT", password)
    with pytest.raises(ValidationError) as caught:
        Settings()
    assert password not in str(caught.value)


def test_utc_and_shanghai_schedule_display() -> None:
    saved_at = datetime(2026, 1, 1, 12, 30, tzinfo=UTC)
    display_at = saved_at.astimezone(SCHEDULE_TIMEZONE)
    assert (display_at.hour, display_at.minute) == (20, 30)
    assert display_at.utcoffset() == timedelta(hours=8)
