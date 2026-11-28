import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import httpx
import pytest
from app.agents.dedupe_rank import dedupe_rank
from app.config import Settings
from app.github.client import GitHubFetcher
from app.github.pr_publisher import PRPublisher
from app.github.review_messages import finding_body, notice_body, notice_marker, summary_body
from app.schemas import ReviewNotice, ReviewQuota, ReviewResult, ReviewTelemetry
from conftest import verified


@pytest.mark.parametrize(
    "scenario,title",
    [
        ("clean", "Review completed"),
        ("skipped", "Review skipped"),
        ("partial", "Partial review"),
        ("finding", "findings to review"),
    ],
)
def test_review_message_states(bundle, candidate, scenario, title):
    if scenario == "skipped":
        bundle.hunks = []
    if scenario == "partial":
        bundle.warnings = ["Missing source for parser"]
        bundle.sast_status = "timeout"
    bundle.commit_subjects = ["Fix authentication"]
    result = ReviewResult(
        bundle=bundle,
        findings=dedupe_rank([verified(candidate)]) if scenario == "finding" else [],
        telemetry=ReviewTelemetry(),
    )
    body = summary_body(result, [])
    assert title in body
    assert "<summary>Run configuration</summary>" in body
    assert "<summary>Commit context</summary>" in body
    assert "Checks remain neutral" in body
    if scenario == "skipped":
        assert "No model review was run" in body and "### Change overview" not in body
    if scenario == "partial":
        assert "Missing source for parser" in body and "Review skipped" not in body


def test_finding_markup_is_safe_and_patch_cannot_close_code_fence(bundle, candidate):
    candidate.reasoning = "@team <script>bad()</script>\n# injected heading | cell"
    candidate.suggested_patch = "```\n@team <script>literal code</script>\n```"
    result = ReviewResult(
        bundle=bundle, findings=dedupe_rank([verified(candidate)]), telemetry=ReviewTelemetry()
    )
    body = finding_body(result, 0)
    assert "&#64;team" in body and "&lt;script&gt;" in body
    assert "\n# injected heading" not in body
    assert "````\n```" in body
    assert "<summary>Verification and attempted refutation</summary>" in body
    assert "<summary>Suggested patch" in body


def test_limit_notice_has_real_allowance_and_no_fake_automatic_retry(bundle):
    quota = ReviewQuota(used=20, limit=20, resets_at=datetime(2026, 11, 29, tzinfo=UTC))
    body = notice_body(ReviewNotice(context=bundle.context, status="limit_reached", quota=quota))
    assert "> [!WARNING]" in body and "20/20" in body
    assert "2026-11-29T00:00:00+00:00" in body
    assert "does not automatically retry" in body
    assert "Trigger review" not in body


def test_notices_deduplicate_and_do_not_prevent_a_later_review(bundle):
    async def run():
        reviews = []
        checks = []

        def respond(request):
            if request.method == "GET":
                if request.url.path.endswith("/reviews"):
                    return httpx.Response(200, json=reviews)
                if request.url.path.endswith("/check-runs"):
                    return httpx.Response(200, json={"check_runs": checks})
                return httpx.Response(200, json={"head": {"sha": bundle.context.head_sha}})
            if request.url.path.endswith("/reviews"):
                import json

                reviews.append(
                    {
                        **json.loads(request.content),
                        "user": {"login": "triagelens[bot]", "type": "Bot"},
                    }
                )
            elif request.method == "POST":
                checks.append({"id": 1, "app": {"id": 42}})
            return httpx.Response(201, json={"id": 1})

        async with httpx.AsyncClient(
            base_url="https://api.github.com", transport=httpx.MockTransport(respond)
        ) as client:
            github = GitHubFetcher(Settings(_env_file=None), client)
            github.app_identity = AsyncMock(return_value=(42, "triagelens"))
            github.installation_headers = AsyncMock(return_value={})
            publisher = PRPublisher(github, enabled=True)
            notice = ReviewNotice(context=bundle.context, status="paused")
            await publisher.publish_notice(notice)
            await publisher.publish_notice(notice)
            assert len(reviews) == 1
            await publisher.publish(
                ReviewResult(bundle=bundle, findings=[], telemetry=ReviewTelemetry())
            )
            assert len(reviews) == 2 and len(checks) == 1

    asyncio.run(run())


def test_quota_notices_are_scoped_to_the_reset_day(bundle):
    first = ReviewNotice(
        context=bundle.context,
        status="limit_reached",
        quota=ReviewQuota(used=20, limit=20, resets_at=datetime(2026, 11, 29, tzinfo=UTC)),
    )
    second = first.model_copy(deep=True)
    second.quota.resets_at = datetime(2026, 11, 30, tzinfo=UTC)
    assert notice_marker(first) != notice_marker(second)
