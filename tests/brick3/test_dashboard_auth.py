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
        response = client.get("/api/reviews", headers={"X-TriageLens-Key": "a" * 32, "X-TriageLens-User": "alice"})
        assert response.status_code == 503
        assert "STORAGE_ENABLED" in response.json()["detail"]


def test_gateway_accepts_legacy_header_during_the_rename():
    settings = Settings(_env_file=None, dashboard_api_key="a" * 32)
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/reviews", headers={f"X-{LEGACY_BRAND}-Key": "a" * 32, f"X-{LEGACY_BRAND}-User": "alice"}).status_code == 503


@pytest.mark.parametrize("mode", [False, True])
def test_gateway_never_accepts_an_unverified_user_or_empty_secret(mode):
    with TestClient(create_app(Settings(_env_file=None, multi_tenant_enabled=mode))) as client:
        assert client.get("/api/reviews", headers={"X-TriageLens-User": "alice"}).status_code == 503
    with TestClient(create_app(Settings(_env_file=None, multi_tenant_enabled=mode, dashboard_api_key="k" * 32))) as client:
        assert client.get("/api/reviews", headers={"X-TriageLens-Key": "k" * 32}).status_code == 401
        assert client.get("/api/activity/calendar", headers={"X-TriageLens-Key": "wrong", "X-TriageLens-User": "alice"}).status_code == 401
