"""Review publication with valid head-line anchors and a dry-run default."""

import asyncio
from collections.abc import Callable

from app.compat import LEGACY_BRAND, LEGACY_NAMESPACE
from app.github.client import GitHubFetcher
from app.github.review_messages import (
    finding_body,
    location,
    notice_body,
    notice_marker,
    result_status,
    summary_body,
)
from app.schemas import PRContext, PublishResult, ReviewNotice, ReviewResult


class PRPublisher:
    def __init__(self, github: GitHubFetcher, *, enabled: bool = False) -> None:
        self.github = github
        self.enabled = enabled
        self.lock = asyncio.Lock()

    async def publish(self, result: ReviewResult) -> PublishResult:
        async with self.lock:
            return await self._publish(result)

    async def _ensure_check(
        self, context: PRContext, publication: PublishResult, headers: dict[str, str], status: str
    ) -> None:
        repo = f"/repos/{context.repo_full_name}"
        app_id, _ = await self.github.app_identity()
        response = await self.github.client.get(
            f"{repo}/commits/{context.head_sha}/check-runs",
            params={"app_id": app_id, "per_page": 100},
            headers=headers,
        )
        response.raise_for_status()
        existing = [
            c
            for c in response.json().get("check_runs", [])
            if c.get("app", {}).get("id") == app_id
            and c.get("name", "TriageLens") in {"TriageLens", LEGACY_BRAND}
        ]
        body = {**publication.check, "output": {"title": "TriageLens review", "summary": status}}
        if existing:
            # Keep one check on retry after a review was accepted but check creation failed.
            body.pop("head_sha")
            response = await self.github.client.patch(
                f"{repo}/check-runs/{existing[0]['id']}",
                headers=headers,
                json=body,
            )
        else:
            response = await self.github.client.post(
                f"{repo}/check-runs", headers=headers, json=body
            )
        response.raise_for_status()

    async def _publish(self, result: ReviewResult) -> PublishResult:
        bundle = result.bundle
        context = bundle.context
        comments: list[dict[str, str | int]] = []
        fallback: list[str] = []
        indices = []
        for index, finding in enumerate(result.findings):
            if finding.tier != "post_to_pr":
                continue
            candidate = finding.candidate
            valid = sorted(
                {
                    line.head_line
                    for h in bundle.hunks
                    if h.file == candidate.file
                    for line in h.lines
                    if line.kind != "deletion"
                    and line.head_line
                    and candidate.line_start <= line.head_line <= candidate.line_end
                }
            )
            body = finding_body(result, index)
            if valid:
                comments.append(
                    {"path": candidate.file, "line": valid[0], "side": "RIGHT", "body": body}
                )
                indices.append(index)
            else:
                fallback.append(f"{location(candidate.file, candidate.line_start)}\n\n{body}")
        _, title, message = result_status(result)
        status = f"{title}. {message}"
        marker = f"<!-- triagelens:{context.head_sha} -->"
        summary = summary_body(result, fallback)
        publication = PublishResult(
            dry_run=not self.enabled,
            inline_comments=comments,
            summary=summary[:60000],
            check={
                "name": "TriageLens",
                "head_sha": context.head_sha,
                "status": "completed",
                "conclusion": "neutral",
                "external_id": context.delivery_id,
            },
        )

        def mark_inline_published() -> None:
            for index in indices:
                result.findings[index].posted_to_pr = True

        await self._submit(context, publication, marker, status, mark_inline_published)
        return publication

    async def publish_notice(self, notice: ReviewNotice) -> PublishResult:
        async with self.lock:
            summary = notice_body(notice)
            publication = PublishResult(
                dry_run=not self.enabled,
                summary=summary,
                check={
                    "name": "TriageLens",
                    "head_sha": notice.context.head_sha,
                    "status": "completed",
                    "conclusion": "neutral",
                    "external_id": notice.context.delivery_id,
                },
            )
            marker = notice_marker(notice)
            await self._submit(notice.context, publication, marker, summary)
            return publication

    async def _submit(
        self,
        context: PRContext,
        publication: PublishResult,
        marker: str,
        status: str,
        on_inline_published: Callable[[], None] | None = None,
    ) -> None:
        if not self.enabled:
            return
        comments = publication.inline_comments
        client = self.github.client
        headers = await self.github.installation_headers(context, write=True)
        _, app_slug = await self.github.app_identity()
        repo = f"/repos/{context.repo_full_name}"
        pr = f"{repo}/pulls/{context.pr_number}"
        response = await client.get(pr, headers=headers)
        response.raise_for_status()
        if response.json()["head"]["sha"] != context.head_sha:
            publication.warnings.append("PR head changed; stale review was not published")
            return
        # One review per head SHA, even across process restarts or reopened webhook deliveries.
        for page in range(1, 32):
            existing = await client.get(
                f"{pr}/reviews", params={"per_page": 100, "page": page}, headers=headers
            )
            existing.raise_for_status()
            reviews = existing.json()
            if any(
                (
                    marker in (r.get("body") or "")
                    or marker.replace("triagelens:", f"{LEGACY_NAMESPACE}:")
                    in (r.get("body") or "")
                )
                and r.get("user", {}).get("login") == f"{app_slug}[bot]"
                and r.get("user", {}).get("type") == "Bot"
                for r in reviews
            ):
                publication.warnings.append("Review already exists for this head SHA")
                await self._ensure_check(context, publication, headers, status)
                return
            if len(reviews) < 100:
                break
        else:
            raise RuntimeError("Too many reviews to safely deduplicate publication")
        review_payload = {
            "commit_id": context.head_sha,
            "event": "COMMENT",
            "body": publication.summary,
            "comments": comments,
        }
        response = await client.post(f"{pr}/reviews", headers=headers, json=review_payload)
        if response.status_code == 422 and comments:
            publication.warnings.append("GitHub rejected inline anchors; findings moved to summary")
            publication.summary = (
                publication.summary
                + "\n\n"
                + "\n\n".join(
                    location(str(c["path"]), int(c["line"])) + "\n\n" + str(c["body"])
                    for c in comments
                )
            )[:60000]
            response = await client.post(
                f"{pr}/reviews",
                headers=headers,
                json={
                    "commit_id": context.head_sha,
                    "event": "COMMENT",
                    "body": publication.summary,
                },
            )
        else:
            response.raise_for_status()
            if comments and on_inline_published is not None:
                on_inline_published()
        response.raise_for_status()
        await self._ensure_check(context, publication, headers, status)
