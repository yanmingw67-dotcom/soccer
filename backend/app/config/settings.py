from pathlib import Path
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import Field, SecretStr, StringConstraints
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

SCHEDULE_TIMEZONE = ZoneInfo("Asia/Shanghai")
NonEmpty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FRA_", hide_input_in_errors=True)

    db_host: NonEmpty
    db_port: int = Field(default=5432, ge=1, le=65535)
    db_name: NonEmpty
    db_user: NonEmpty
    db_password: SecretStr = Field(min_length=1, repr=False)
    raw_root: Path = Path("data/raw")
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    @property
    def database_url(self) -> URL:
        return URL.create(
            "postgresql+psycopg",
            username=self.db_user,
            password=self.db_password.get_secret_value(),
            host=self.db_host,
            port=self.db_port,
            database=self.db_name,
        )
