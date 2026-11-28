import hashlib
import hmac
import json
import os
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import urlencode
from uuid import uuid4

import psycopg
import pytest
from app.compat import LOCAL_DATABASE_URL
from app.config import Settings
from app.main import create_app
from app.storage.replay import load_fixture
from fastapi.testclient import TestClient
from psycopg import sql
from pydantic import SecretStr


@pytest.fixture
def database_url():
    base = os.environ.get(
        "TEST_DATABASE_URL", LOCAL_DATABASE_URL
    )
    name = "tb_mt_" + uuid4().hex
    with psycopg.connect(base, autocommit=True) as connection:
        connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))
    separator = "&" if "?" in base else "?"
    yield base + separator + urlencode({"options": f"-csearch_path={name}"})
    with psycopg.connect(base, autocommit=True) as connection:
        connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(name)))


def _signed(data: dict, event: str, delivery: str | None = None) -> tuple[bytes, dict[str, str]]:
    body = json.dumps(data).encode()
    return body, {
        "X-Hub-Signature-256": "sha256=" + hmac.new(b"secret", body, hashlib.sha256).hexdigest(),
        "X-GitHub-Delivery": delivery or str(uuid4()),
        "X-GitHub-Event": event,
    }


def _pr_payload(installation_id: int | None) -> dict:
    return {
        "action": "opened",
        "repository": {"full_name": "acme/demo"},
        "installation": {"id": installation_id} if installation_id is not None else None,
        "pull_request": {"number": 1, "head": {"sha": "head"}, "base": {"sha": "base"}},
    }


def test_webhook_requires_claimed_installation_enforces_quota_and_lifecycle(database_url):
    worker = Mock()
    worker.start = AsyncMock()
    worker.close = AsyncMock()
    settings = Settings(
        _env_file=None,
        storage_enabled=True,
        multi_tenant_enabled=True,
        install_daily_limit=2,
        database_url=database_url,
        github_webhook_secret=SecretStr("secret"),
    )
    with TestClient(create_app(settings, worker)) as client:
        body, headers = _signed(_pr_payload(777), "pull_request")
        res = client.post("/webhooks/github", content=body, headers=headers)
        assert res.status_code == 200
        assert res.json()["reason"] == "installation_unclaimed"
        worker.enqueue.assert_not_called()

        body, headers = _signed(
            {
                "action": "created",
                "installation": {"id": 777, "account": {"login": "alice", "type": "User"}},
            },
            "installation",
        )
        assert client.post("/webhooks/github", content=body, headers=headers).status_code == 200

        body, headers = _signed(_pr_payload(777), "pull_request")
        res = client.post("/webhooks/github", content=body, headers=headers)
        assert res.json()["reason"] == "installation_unclaimed"
        worker.enqueue.assert_not_called()

        with psycopg.connect(database_url, autocommit=True) as conn:
            conn.execute("UPDATE github_installations SET status='active' WHERE installation_id=777")
            conn.execute(
                "INSERT INTO user_installations (user_id, installation_id) VALUES ('github:1', 777)"
            )

        with psycopg.connect(database_url, autocommit=True) as conn:
            conn.execute(
                "INSERT INTO project_settings (installation_id, repo_full_name, automatic_reviews) "
                "VALUES (777, 'acme/demo', false)"
            )
        body, headers = _signed(_pr_payload(777), "pull_request")
        paused = client.post("/webhooks/github", content=body, headers=headers)
        assert paused.json()["reason"] == "reviews_paused"
        worker.enqueue.assert_not_called()
        with psycopg.connect(database_url, autocommit=True) as conn:
            assert (
                conn.execute(
                    "SELECT daily_count FROM github_installations WHERE installation_id=777"
                ).fetchone()[0]
                == 0
            )
            conn.execute("UPDATE project_settings SET automatic_reviews=true")

        delivery = str(uuid4())
        body, headers = _signed(_pr_payload(777), "pull_request", delivery=delivery)
        with patch.object(
            client.app.state.store, "automatic_reviews_enabled",
            new=AsyncMock(side_effect=RuntimeError("storage unavailable")),
        ), pytest.raises(RuntimeError, match="storage unavailable"):
            client.post("/webhooks/github", content=body, headers=headers)
        assert client.post("/webhooks/github", content=body, headers=headers).status_code == 202
        assert (
            client.post("/webhooks/github", content=body, headers=headers).json()["status"]
            == "duplicate_ignored"
        )
        assert worker.enqueue.call_count == 1

        body, headers = _signed(_pr_payload(777), "pull_request")
        assert client.post("/webhooks/github", content=body, headers=headers).status_code == 202
        assert worker.enqueue.call_count == 2

        body, headers = _signed(_pr_payload(777), "pull_request")
        assert client.post("/webhooks/github", content=body, headers=headers).status_code == 429
        assert worker.enqueue.call_count == 2

        body, headers = _signed(
            {"action": "suspend", "installation": {"id": 777}},
            "installation",
        )
        assert client.post("/webhooks/github", content=body, headers=headers).status_code == 200
        body, headers = _signed(_pr_payload(777), "pull_request")
        assert client.post("/webhooks/github", content=body, headers=headers).json()["reason"] == (
            "installation_unclaimed"
        )

        body, headers = _signed(
            {"action": "unsuspend", "installation": {"id": 777}},
            "installation",
        )
        assert client.post("/webhooks/github", content=body, headers=headers).status_code == 200

        body, headers = _signed(
            {"action": "deleted", "installation": {"id": 777}},
            "installation",
        )
        assert client.post("/webhooks/github", content=body, headers=headers).status_code == 200
        body, headers = _signed(_pr_payload(777), "pull_request")
        assert client.post("/webhooks/github", content=body, headers=headers).json()["reason"] == (
            "installation_unclaimed"
        )


@pytest.mark.parametrize("mode", [False, True])
@pytest.mark.parametrize("replay_mode", [False, True])
def test_tenant_isolation_scopes_reviews_and_telemetry(database_url, mode, replay_mode):
    settings = Settings(
        _env_file=None,
        app_env="prod",
        storage_enabled=True,
        multi_tenant_enabled=mode,
        demo_replay_mode=replay_mode,
        dashboard_api_key=SecretStr("k" * 32),
        database_url=database_url,
    )
    with TestClient(create_app(settings)) as client:
        with psycopg.connect(database_url, autocommit=True) as conn:
            conn.execute(
                "INSERT INTO github_installations (installation_id, account_login, status) "
                "VALUES (101, 'alice', 'active'), (202, 'bob', 'active')"
            )
            conn.execute(
                "INSERT INTO user_installations (user_id, installation_id) "
                "VALUES ('github:1', 101), ('github:2', 202)"
            )

        with psycopg.connect(database_url, autocommit=True) as conn:
            conn.execute("INSERT INTO user_repository_access VALUES ('github:1', 101, 'acme/platform'), ('github:2', 202, 'acme/platform')")

        r1 = load_fixture("auth_sqli_pr").result.model_copy(deep=True)
        r1.bundle.context.installation_id = 101
        r2 = load_fixture("clean_small_pr").result.model_copy(deep=True)
        r2.bundle.context.installation_id = 202

        client.portal.call(client.app.state.store.save, r1, "base_8b", "rev-alice")
        client.portal.call(client.app.state.store.save, r2, "base_8b", "rev-bob")

        assert client.get("/api/reviews", headers={"X-TriageLens-Key": "k" * 32}).status_code == 401

        h_alice = {"X-TriageLens-Key": "k" * 32, "X-TriageLens-User": "github:1"}
        h_bob = {"X-TriageLens-Key": "k" * 32, "X-TriageLens-User": "github:2"}

        alice_response = client.get("/api/reviews", headers=h_alice)
        assert alice_response.headers["Cache-Control"] == "private, no-store"
        alice_list = alice_response.json()
        assert alice_list["total"] == 1
        assert [i["id"] for i in alice_list["items"]] == ["rev-alice"]
        assert client.get("/api/reviews/rev-alice", headers=h_alice).status_code == 200
        assert client.get("/api/reviews/rev-bob", headers=h_alice).status_code == 404
        assert client.get("/api/telemetry/summary", headers=h_alice).json()["reviews"] == 1

        alice_activity = client.get("/api/activity?days=30", headers=h_alice)
        assert alice_activity.status_code == 200
        assert [item["id"] for item in alice_activity.json()] == ["rev-alice"]
        assert alice_activity.json()[0]["candidates"] == len(r1.findings)
        assert "hunks" not in alice_activity.text
        assert client.get("/api/activity?days=91", headers=h_alice).status_code == 422
        with psycopg.connect(database_url, autocommit=True) as conn:
            conn.execute(
                "INSERT INTO reviews (id, model_profile, result, installation_id) "
                "SELECT 'copy-' || n, 'base_8b', result, installation_id "
                "FROM reviews CROSS JOIN generate_series(1, 101) n WHERE id='rev-alice'"
            )
            conn.execute(
                "INSERT INTO reviews (id, model_profile, result, installation_id) "
                "SELECT 'replay-only', 'replay', result, installation_id FROM reviews WHERE id='rev-alice'"
            )
            conn.execute(
                "INSERT INTO reviews (id, model_profile, result, installation_id, created_at) "
                "SELECT 'old-live', 'base_8b', result, installation_id, now() - interval '91 days' "
                "FROM reviews WHERE id='rev-alice'"
            )
        activity = client.get("/api/activity?days=90", headers=h_alice).json()
        assert len(activity) == 102
        calendar = client.get("/api/activity/calendar", headers=h_alice).json()
        assert sum(day["reviews"] for day in calendar) == 103
        assert sum(day["reviews"] for day in client.get("/api/activity/calendar", headers=h_bob).json()) == 1
        assert client.get("/api/activity/calendar?repo=missing/repo", headers=h_alice).json() == []
        assert client.get("/api/activity/calendar").status_code == 401
        assert not {"rev-bob", "replay-only", "old-live"} & {
            item["id"] for item in activity
        }

        bob_list = client.get("/api/reviews", headers=h_bob).json()
        assert bob_list["total"] == 1
        assert [i["id"] for i in bob_list["items"]] == ["rev-bob"]
        assert client.get("/api/reviews/rev-alice", headers=h_bob).status_code == 404

        assert (
            client.post("/api/demo/replay/auth_sqli_pr", headers=h_alice).status_code == 403
        )
        assert client.post("/api/reviews/run/auth_sqli_pr", headers=h_alice).status_code == 403


def test_single_workspace_usage_tracks_acceptance_refunds_and_daily_reset(database_url):
    import asyncio

    worker = Mock()
    worker.start = AsyncMock()
    worker.close = AsyncMock()
    settings = Settings(_env_file=None, storage_enabled=True, multi_tenant_enabled=False,
                        database_url=database_url, github_webhook_secret=SecretStr("secret"))
    with TestClient(create_app(settings, worker)) as client:
        notifier = AsyncMock()
        client.app.state.notify_review_notice = notifier
        with psycopg.connect(database_url, autocommit=True) as conn:
            conn.execute("INSERT INTO github_installations (installation_id, status, daily_limit, daily_count, usage_date) VALUES (777, 'active', 2, 99, CURRENT_DATE - 1)")
        body, headers = _signed(_pr_payload(777), "pull_request")
        assert client.post("/webhooks/github", content=body, headers=headers).status_code == 202
        assert client.post("/webhooks/github", content=body, headers=headers).json()["status"] == "duplicate_ignored"
        worker.enqueue.side_effect = asyncio.QueueFull()
        body, headers = _signed(_pr_payload(777), "pull_request")
        assert client.post("/webhooks/github", content=body, headers=headers).status_code == 503
        worker.enqueue.side_effect = None
        assert client.post("/webhooks/github", content=body, headers=headers).status_code == 202
        body, headers = _signed(_pr_payload(777), "pull_request")
        assert client.post("/webhooks/github", content=body, headers=headers).status_code == 429
        notice = notifier.await_args.args[0]
        assert notice.status == "limit_reached" and notice.quota.used == notice.quota.limit == 2
        assert notice.quota.resets_at.tzinfo is not None
        with psycopg.connect(database_url, autocommit=True) as conn:
            assert conn.execute("SELECT daily_count FROM github_installations WHERE installation_id=777").fetchone()[0] == 2
            conn.execute("UPDATE github_installations SET usage_date=CURRENT_DATE-1")
        assert client.post("/webhooks/github", content=body, headers=headers).status_code == 202
        with psycopg.connect(database_url, autocommit=True) as conn:
            assert conn.execute("SELECT daily_count FROM github_installations WHERE installation_id=777").fetchone()[0] == 1


def test_exact_repository_access_replay_ownership_and_revocation(database_url):
    from app.storage.replay import replay_review_id

    key = "s" * 32
    settings = Settings(_env_file=None, storage_enabled=True, demo_replay_mode=True,
                        multi_tenant_enabled=False, database_url=database_url, dashboard_api_key=key)
    with TestClient(create_app(settings)) as client:
        alice = {"X-TriageLens-Key": key, "X-TriageLens-User": "alice"}
        bob = {"X-TriageLens-Key": key, "X-TriageLens-User": "bob"}
        with psycopg.connect(database_url, autocommit=True) as conn:
            conn.execute("INSERT INTO github_installations (installation_id,status) VALUES (9,'active')")
            conn.execute("INSERT INTO user_installations VALUES ('alice',9),('bob',9)")
            conn.execute("INSERT INTO user_repository_access VALUES ('alice',9,'acme/private'),('bob',9,'acme/public')")
        private = load_fixture("auth_sqli_pr").result.model_copy(deep=True)
        private.bundle.context.installation_id = 9
        private.bundle.context.repo_full_name = "acme/private"
        public = private.model_copy(deep=True)
        public.bundle.context.repo_full_name = "acme/public"
        store = client.app.state.store
        client.portal.call(store.save, private, "base_8b", "private")
        client.portal.call(store.save, public, "base_8b", "public")
        assert client.get("/api/reviews/private", headers=alice).status_code == 200
        assert client.get("/api/reviews/private", headers=bob).status_code == 404
        assert [item["id"] for item in client.get("/api/reviews", headers=bob).json()["items"]] == ["public"]
        assert client.portal.call(store.get, "private") is None
        assert client.portal.call(store.list).total == 0
        assert client.portal.call(store.summary_rows) == []
        first = client.post("/api/demo/replay/auth_sqli_pr", headers=alice).json()
        second = client.post("/api/demo/replay/auth_sqli_pr", headers=bob).json()
        assert first["id"] == replay_review_id("auth_sqli_pr", "alice")
        assert first["id"] != second["id"]
        assert client.get("/api/reviews/" + first["id"], headers=bob).status_code == 404
        assert client.get("/api/reviews/" + second["id"], headers=alice).status_code == 404
        own = load_fixture("clean_small_pr").result
        with pytest.raises(PermissionError):
            async def replace_owner():
                return await store.save(own, "replay", first["id"], owner_user_id="bob")
            client.portal.call(replace_owner)
        with psycopg.connect(database_url, autocommit=True) as conn:
            conn.execute("DELETE FROM user_installations WHERE user_id='alice'")
        assert client.get("/api/reviews/private", headers=alice).status_code == 404
        assert client.get("/api/reviews/" + first["id"], headers=alice).status_code == 200
        with psycopg.connect(database_url, autocommit=True) as conn:
            conn.execute("UPDATE github_installations SET status='suspended' WHERE installation_id=9")
        assert client.get("/api/reviews/public", headers=bob).status_code == 404
