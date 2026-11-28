"""Deterministic GitHub Markdown for review results and pre-review notices."""

import html
import re
from collections import defaultdict

from app.agents.dedupe_rank import severity_label
from app.schemas import ReviewNotice, ReviewResult


def text(value: str, limit: int = 4000) -> str:
    """Keep repository/model text inert in Markdown, HTML, mentions, and tables."""
    value = html.escape(value[:limit], quote=False)
    return re.sub(r"([\\`*_{}\[\]()#+.!|>~-])", r"\\\1", value).replace("@", "&#64;")


def location(file: str, line: int) -> str:
    safe = html.escape(file).replace("@", "&#64;").replace("\n", " ")
    return f"<code>{safe}:{line}</code>"


def code(value: str) -> str:
    fence = "`" * max(3, max((len(m) + 1 for m in re.findall(r"`+", value)), default=3))
    return f"{fence}\n{value}\n{fence}"


def finding_body(result: ReviewResult, index: int) -> str:
    finding = result.findings[index]
    candidate, verification = finding.candidate, finding.verification
    cwe = f" · {text(candidate.cwe_id)}" if candidate.cwe_id else ""
    body = (
        f"### {severity_label(finding)}{cwe}\n\n"
        f"**Confidence:** {verification.calibrated_confidence}/100 · "
        f"**Category:** {text(candidate.category)}\n\n"
        f"**Why this matters**\n\n{text(candidate.reasoning, 6000)}\n\n"
        "<details>\n<summary>Verification and attempted refutation</summary>\n\n"
        f"{text(verification.refutation_attempt, 6000)}\n\n</details>"
    )
    if candidate.suggested_patch:
        body += (
            "\n\n<details>\n<summary>Suggested patch · review before applying</summary>\n\n"
            f"{code(candidate.suggested_patch[:6000])}\n\n</details>"
        )
    return body


def result_status(result: ReviewResult) -> tuple[str, str, str]:
    bundle = result.bundle
    if result.errors or bundle.warnings or bundle.sast_status != "completed":
        return (
            "IMPORTANT",
            "Partial review · incomplete",
            "Some review stages or context could not be completed. Findings below may be incomplete.",
        )
    if not bundle.hunks:
        return (
            "NOTE",
            "Review skipped",
            "No reviewable code changes remained after filtering lockfiles, generated files, binaries, and formatting-only changes. No model review was run.",
        )
    if any(f.tier == "post_to_pr" for f in result.findings):
        return (
            "IMPORTANT",
            "Review completed · findings to review",
            "High-confidence findings are ready for your attention. Check the inline comments and any fallback findings below.",
        )
    return (
        "NOTE",
        "Review completed",
        "No findings met the 80/100 inline-comment threshold. This does not establish that the code is free of defects.",
    )


def summary_body(result: ReviewResult, fallback: list[str]) -> str:
    bundle = result.bundle
    kind, title, message = result_status(result)
    counts = {
        tier: sum(f.tier == tier for f in result.findings)
        for tier in ("post_to_pr", "dashboard_only", "discarded")
    }
    lines = [
        f"<!-- triagelens:{bundle.context.head_sha} -->",
        "## TriageLens review",
        "",
        f"> [!{kind}]",
        f"> **{title}**",
        ">",
        f"> {message}",
        "",
        "### Review results",
        "",
        "| Ready for PR · ≥80 | Logged only · 50–79 | Suppressed · <50 |",
        "| ---: | ---: | ---: |",
        f"| {counts['post_to_pr']} | {counts['dashboard_only']} | {counts['discarded']} |",
        "",
        f"PR findings: {counts['post_to_pr']}. Checks remain neutral; your team decides what ships.",
        "",
    ]
    if bundle.hunks:
        files: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        for hunk in bundle.hunks:
            for line in hunk.lines:
                if line.kind == "addition":
                    files[hunk.file][0] += 1
                elif line.kind == "deletion":
                    files[hunk.file][1] += 1
        lines += [
            "### Change overview",
            "",
            "Reviewed code changes after noise filtering:",
            "",
            "| File | Added | Removed |",
            "| --- | ---: | ---: |",
        ]
        for file, (added, removed) in list(files.items())[:40]:
            lines.append(f"| {text(file, 300)} | +{added} | −{removed} |")
        if len(files) > 40:
            lines.append(f"\n{len(files) - 40} additional files are included in this review.")
        lines.append("")
    if fallback:
        lines += ["### Findings without inline anchors", "", *fallback, ""]
    diagnostics = [*bundle.warnings, *(error.message for error in result.errors)]
    if bundle.sast_status != "completed":
        diagnostics.append(f"Security pre-scan: {bundle.sast_status}.")
    if diagnostics:
        lines += ["<details>", "<summary>Incomplete stages and context warnings</summary>", ""]
        lines += [f"- {text(message, 500)}" for message in diagnostics[:10]]
        lines += ["", "</details>", ""]
    lines += [
        "<details>",
        "<summary>Run configuration</summary>",
        "",
        f"- Depth: {bundle.depth_mode.value} (selected from change size and critical paths).",
        f"- Security pre-scan: {bundle.sast_status}.",
        "- Confidence policy: ≥80 inline; 50–79 dashboard only; <50 suppressed.",
        f"- Reviewed head: {text(bundle.context.head_sha, 80)}.",
        "",
        "</details>",
    ]
    if bundle.commit_subjects:
        lines += ["", "<details>", "<summary>Commit context</summary>", ""]
        lines += [f"- {text(subject, 300)}" for subject in bundle.commit_subjects[:15]]
        lines += ["", "</details>"]
    return "\n".join(lines)


def notice_marker(notice: ReviewNotice) -> str:
    # A new daily allowance must not reuse a prior day's reset notice.
    day = (
        f":{notice.quota.resets_at.date().isoformat()}"
        if notice.status == "limit_reached" and notice.quota
        else ""
    )
    return f"<!-- triagelens:{notice.context.head_sha}:notice:{notice.status}{day} -->"


def notice_body(notice: ReviewNotice) -> str:
    context = notice.context
    marker = notice_marker(notice)
    if notice.status == "limit_reached":
        quota = notice.quota
        details = "The installation's daily review allowance has been used. No model review ran for this event."
        if quota is not None:
            details += f"\n>\n> **Usage:** {quota.used}/{quota.limit} accepted review runs. **Resets:** {quota.resets_at.isoformat()} (database day boundary)."
        title, kind = "Review limit reached", "WARNING"
        next_step = "After the daily reset, reopen the PR or push a new commit to request a review. TriageLens does not automatically retry skipped events."
    else:
        title, kind = "Automatic reviews paused", "NOTE"
        details = "Automatic reviews are disabled for this repository. No model review ran and no quota was consumed."
        next_step = "Enable automatic reviews in the project's review settings, then reopen the PR or push a new commit."
    return f"{marker}\n## TriageLens review\n\n> [!{kind}]\n> **{title}**\n>\n> {details}\n\n{next_step}\n\n<details>\n<summary>Run details</summary>\n\n- Event: {context.action}.\n- Head: {text(context.head_sha, 80)}.\n- No actionable review comments were generated for this event.\n- Checks remain neutral.\n\n</details>"
