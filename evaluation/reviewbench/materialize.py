"""Read pinned Git blobs without checkout, hooks, dependency installs, or code execution."""

import hashlib
import os
import subprocess
from pathlib import Path

from app.schemas import PRContext, PRSource

from evaluation.reviewbench.io import write_json
from evaluation.reviewbench.models import Case, Prepared, safe_path


def git(directory: Path, *args: str) -> bytes:
    env = {
        **os.environ,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_COUNT": "0",
    }
    # Do not permit inherited Git overrides to redirect the object database or worktree.
    for key in list(env):
        if key.startswith("GIT_") and key not in {
            "GIT_CONFIG_NOSYSTEM",
            "GIT_CONFIG_GLOBAL",
            "GIT_TERMINAL_PROMPT",
            "GIT_CONFIG_COUNT",
        }:
            del env[key]
    result = subprocess.run(
        [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "protocol.file.allow=never",
            "-c",
            "protocol.ext.allow=never",
            "-C",
            str(directory),
            *args,
        ],
        env=env,
        capture_output=True,
        timeout=180,
        check=False,
    )
    if result.returncode:
        # Preserve diagnostic without printing credentials from inherited configuration.
        raise RuntimeError(f"Git operation {args[0]} failed (exit {result.returncode})")
    return result.stdout


def materialize(case: Case, cache: Path, output: Path, *, max_bytes: int = 10_000_000) -> None:
    if output.exists():
        raise ValueError("Prepared case already exists")
    repository = cache / case.repository.replace("/", "_")
    if not repository.exists():
        repository.mkdir(parents=True)
        git(repository, "init", "--bare")
    # Mirrors retain the exact evaluation commits, independent of subsequent upstream rewrites.
    url = f"https://github.com/review-bench/{case.repository.replace('/', '_')}.git"
    for revision in (case.base, case.head):
        try:
            git(repository, "cat-file", "-e", f"{revision}^{{commit}}")
        except RuntimeError:
            git(repository, "fetch", "--no-tags", "--depth=1", url, revision)
        actual = git(repository, "rev-parse", f"{revision}^{{commit}}").decode().strip()
        if actual != revision:
            raise ValueError("Fetched revision mismatch")
    diff = git(
        repository,
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        "--unified=15",
        case.base,
        case.head,
        "--",
    )
    names = git(
        repository,
        "diff",
        "--name-only",
        "-z",
        "--diff-filter=ACMRT",
        "--no-renames",
        case.base,
        case.head,
        "--",
    )
    files: dict[str, str] = {}
    used = len(diff)
    if used > max_bytes:
        raise ValueError("Diff exceeds case budget; no silent truncation is permitted")
    for raw_name in names.split(b"\0"):
        if not raw_name:
            continue
        name = safe_path(raw_name.decode("utf-8"))
        # Only regular blobs; do not follow symlinks or submodules.
        entry = git(repository, "ls-tree", case.head, "--", name).split(b"\t", 1)[0]
        if not entry.startswith((b"100644 blob ", b"100755 blob ")):
            raise ValueError("Non-regular changed file is unsupported")
        size = int(git(repository, "cat-file", "-s", f"{case.head}:{name}"))
        if size > 1_000_000 or used + size > max_bytes:
            raise ValueError("Changed source exceeds case budget")
        blob = git(repository, "show", f"{case.head}:{name}")
        used += len(blob)
        if b"\0" not in blob:
            files[name] = blob.decode("utf-8", errors="replace")
    rules = ""
    for name in ("REVIEW.md", "CLAUDE.md"):
        try:
            size = int(git(repository, "cat-file", "-s", f"{case.head}:{name}"))
            if size > 100_000:
                raise ValueError("Repository rules exceed budget")
            rules = git(repository, "show", f"{case.head}:{name}").decode("utf-8")
            break
        except RuntimeError:
            continue
    prepared = Prepared(
        case_id=case.id,
        diff_sha256=hashlib.sha256(diff).hexdigest(),
        source=PRSource(
            context=PRContext(
                delivery_id=case.id,
                action="opened",
                repo_full_name=case.repository,
                pr_number=case.pr_number,
                base_sha=case.base,
                head_sha=case.head,
            ),
            diff=diff.decode("utf-8", errors="replace"),
            files=files,
            review_rules=rules,
        ),
    )
    write_json(output, prepared.model_dump(mode="json"))
