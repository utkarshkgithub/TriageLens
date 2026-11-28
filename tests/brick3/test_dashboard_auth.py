"""The browser gateway must be the only production dashboard entry point."""
import pytest
from app.compat import LEGACY_BRAND
from app.config import Settings
from app.main import create_app
from fastapi.testclient import TestClient
from pydantic import ValidationError


def test_production_requires_a_backend_gateway_secret():
    with pytest.raises(ValidationError, match="DASHBOARD_API_KEY"):
        Settings(_env_file=None, app_env="prod")


def test_dashboard_api_rejects_missing_or_incorrect_gateway_key():
    settings = Settings(_env_file=None, dashboard_api_key="a" * 32)
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/reviews").status_code == 401
        assert client.post("/api/demo/replay/auth_sqli_pr").status_code == 401
        assert client.get("/api/reviews", headers={"X-TriageLens-Key": "wrong"}).status_code == 401
        assert client.get("/health").status_code == 200
        # A valid gateway reaches the storage handler; storage is disabled in this test.
        response = client.get("/api/reviews", headers={"X-TriageLens-Key": "a" * 32})
        assert response.status_code == 503
        assert "STORAGE_ENABLED" in response.json()["detail"]


def test_gateway_accepts_legacy_header_during_the_rename():
    settings = Settings(_env_file=None, dashboard_api_key="a" * 32)
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/reviews", headers={f"X-{LEGACY_BRAND}-Key": "a" * 32}).status_code == 503
