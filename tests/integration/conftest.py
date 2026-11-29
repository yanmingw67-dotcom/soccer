import os

import pytest
from pydantic import SecretStr

from backend.app.config.settings import Settings


@pytest.fixture(scope="session")
def api_settings() -> Settings:
    if os.getenv("FRA_REQUIRE_POSTGRES") != "1":
        pytest.skip("BLOCKED: run the documented isolated real PostgreSQL suite")
    return Settings()


@pytest.fixture(scope="session")
def migration_settings(api_settings: Settings) -> Settings:
    return Settings(
        db_host=api_settings.db_host,
        db_port=api_settings.db_port,
        db_name=api_settings.db_name,
        db_user="fra_migrator",
        db_password=SecretStr(os.environ["FRA_MIGRATION_PASSWORD"]),
    )
