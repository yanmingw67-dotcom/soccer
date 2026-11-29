import socket
from collections.abc import Iterator

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import Engine, inspect, text

from backend.app.config.settings import Settings
from backend.app.db.connection import build_engine, transaction
from backend.app.main import create_app


@pytest.fixture
def migration_engine(migration_settings: Settings) -> Iterator[Engine]:
    engine = build_engine(migration_settings)
    try:
        yield engine
    finally:
        engine.dispose()


def test_upgrade_empty_database_to_current_head(
    migration_engine: Engine, migration_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert inspect(migration_engine).get_table_names(schema="fra") == []
    monkeypatch.setenv("FRA_DB_USER", migration_settings.db_user)
    monkeypatch.setenv("FRA_DB_PASSWORD", migration_settings.db_password.get_secret_value())
    config = Config("alembic.ini")
    head = ScriptDirectory.from_config(config).get_current_head()
    assert head == "0001_p0_baseline"

    revision_query = text("SELECT version_num FROM fra.alembic_version")
    command.upgrade(config, "head")
    command.upgrade(config, "head")
    with migration_engine.connect() as connection:
        assert connection.execute(revision_query).scalar() == head
    command.downgrade(config, "base")
    with migration_engine.connect() as connection:
        assert connection.execute(revision_query).first() is None
    with migration_engine.begin() as connection:
        connection.execute(text("DROP TABLE fra.alembic_version"))


def test_real_postgresql_ready_utc_and_api_permissions(api_settings: Settings) -> None:
    with TestClient(create_app(api_settings)) as client:
        response = client.get("/health/ready")
        assert response.status_code == 200
        assert response.json() == {"status": "ready"}

    engine = build_engine(api_settings)
    try:
        with engine.connect() as connection:
            assert connection.execute(text("SHOW timezone")).scalar_one() == "UTC"
            assert int(connection.execute(text("SHOW server_version_num")).scalar_one()) >= 170000
            role = connection.execute(
                text(
                    "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls "
                    "FROM pg_roles WHERE rolname = current_user"
                )
            ).one()
            assert tuple(role) == (False, False, False, False, False)
            privileges = connection.execute(
                text(
                    "SELECT has_schema_privilege(current_user, 'fra', 'USAGE'), "
                    "has_schema_privilege(current_user, 'public', 'CREATE'), "
                    "has_database_privilege(current_user, current_database(), 'TEMPORARY')"
                )
            ).one()
            assert tuple(privileges) == (False, False, False)
    finally:
        engine.dispose()


def test_ready_returns_503_for_unavailable_postgres(api_settings: Settings) -> None:
    # Reserve a TCP port without accepting connections. The real psycopg driver must fail.
    with socket.socket() as endpoint:
        endpoint.bind(("127.0.0.1", 0))
        settings = api_settings.model_copy(
            update={"db_host": "127.0.0.1", "db_port": endpoint.getsockname()[1]}
        )
        with TestClient(create_app(settings)) as client:
            assert client.get("/health/live").status_code == 200
            response = client.get("/health/ready")

    assert response.status_code == 503
    assert response.json() == {"status": "not_ready"}


@pytest.fixture
def transaction_table(migration_engine: Engine) -> Iterator[None]:
    with migration_engine.begin() as connection:
        connection.execute(text("CREATE TABLE fra.p0_transaction_test (id integer PRIMARY KEY)"))
    try:
        yield
    finally:
        with migration_engine.begin() as connection:
            connection.execute(text("DROP TABLE fra.p0_transaction_test"))


def test_transaction_commit_and_rollback(migration_engine: Engine, transaction_table: None) -> None:
    with transaction(migration_engine) as session:
        session.execute(text("INSERT INTO fra.p0_transaction_test VALUES (1)"))
    with pytest.raises(RuntimeError, match="abort"):
        with transaction(migration_engine) as session:
            session.execute(text("INSERT INTO fra.p0_transaction_test VALUES (2)"))
            raise RuntimeError("abort")

    with migration_engine.connect() as connection:
        ids = connection.execute(text("SELECT id FROM fra.p0_transaction_test")).scalars()
        assert ids.all() == [1]
