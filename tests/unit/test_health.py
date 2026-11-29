from fastapi.testclient import TestClient
from pydantic import SecretStr

from backend.app.config.settings import Settings
from backend.app.main import create_app


def test_liveness_does_not_require_opening_a_database_connection() -> None:
    settings = Settings(
        db_host="127.0.0.1", db_name="fra", db_user="fra_api", db_password=SecretStr("test-only")
    )
    with TestClient(create_app(settings)) as client:
        response = client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "live"}
