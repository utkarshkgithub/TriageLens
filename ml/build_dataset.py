"""Build zero-leakage, schema-validated training & validation JSONL datasets for LoRA."""

from __future__ import annotations

import argparse
import collections
import difflib
import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal

import certifi
import httpx
from app.config import Settings
from app.llm.prompts import build_finder_suffix, build_shared_prefix, build_verifier_prompt
from app.pipeline.ast_extractor import extract_context, load_review_rules
from app.pipeline.depth_router import route_depth
from app.pipeline.diff_cleaner import clean_diff
from app.pipeline.sast_scanner import _supported_extensions
from app.schemas import (
    CleanedHunk,
    FinderCandidate,
    FinderOutput,
    PRContext,
    PRSource,
    ReviewBundle,
    SastHint,
    VerifierOutput,
)

from ml.dataset_sources import (
    CACHE_DIR,
    HELDOUT_PATH,
    REVIEWBENCH_DIR,
    CuratedSpec,
    ExclusionIndex,
    load_code_security_specs,
    load_cvefixes_specs,
    load_github_codereview_specs,
    load_mahdin70_specs,
    load_primevul_specs,
)
from ml.mine_errors import DEFAULT_BASELINE_ERRORS, DEFAULT_SINGLE_ERRORS, mine_errors
from ml.teacher import (
    ORACLE_CACHE_PATH,
    TeacherConfig,
    detect_teacher_config,
    is_valid_verifier_prose,
    populate_oracle_cache,
    refine_row_with_teacher,
    strip_cve_trivia,
)

DATA_DIR = Path("ml/data")
DEFAULT_SUMMARY_PATH = Path("ml/artifacts/mined_error_summary.json")
MAX_PROMPT_CHARS = 11500


def _make_unified_diff(file_path: str, before: str, after: str) -> str:
    after_norm = after.rstrip() + "\n"
    before_norm = before.rstrip() + "\n" if before else ""
    return f"diff --git a/{file_path} b/{file_path}\n" + "".join(
        difflib.unified_diff(
            before_norm.splitlines(keepends=True),
            after_norm.splitlines(keepends=True),
            fromfile=f"a/{file_path}",
            tofile=f"b/{file_path}",
            n=3,
        )
    )


def _batch_semgrep_scan(
    specs: list[CuratedSpec],
    rules_dir: Path,
) -> dict[str, list[dict[str, Any]]]:
    """Run Semgrep once across all unique eligible snippets keyed by (uid, rel_path)."""
    if not rules_dir.is_dir():
        return {}
    supported = _supported_extensions(rules_dir)
    eligible: dict[str, tuple[str, str]] = {}
    for spec in specs:
        suffix = Path(spec.file_path).suffix.lower()
        if supported is not None and suffix not in supported:
            continue
        eligible[spec.uid] = (spec.file_path, spec.after_code)

    if not eligible:
        return {}

    venv_semgrep = Path(sys.executable).with_name("semgrep")
    executable = (
        str(venv_semgrep)
        if venv_semgrep.exists()
        else shutil.which("semgrep") or str(venv_semgrep)
    )

    with tempfile.TemporaryDirectory(prefix="triagelens-ml-sast-") as tmpdir:
        root = Path(tmpdir)
        for uid, (rel_path, code) in eligible.items():
            target = root / uid / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(code, encoding="utf-8")

        env = {
            **os.environ,
            "SEMGREP_SEND_METRICS": "off",
            "SEMGREP_ENABLE_VERSION_CHECK": "0",
            "SSL_CERT_FILE": os.environ.get("SSL_CERT_FILE", certifi.where()),
            "SEMGREP_LOG_FILE": str(root / ".semgrep.log"),
            "SEMGREP_SETTINGS_FILE": str(root / ".semgrep-settings.yml"),
        }
        cmd = [
            executable,
            "scan",
            "--json",
            "--quiet",
            "--config",
            str(rules_dir),
            "--metrics=off",
            "--disable-version-check",
            "--no-git-ignore",
            "--jobs=2",
            "--timeout=3",
            "--max-target-bytes=1000000",
            ".",
        ]
        try:
            proc = subprocess.run(cmd, cwd=root, env=env, capture_output=True, text=True, timeout=120)
            if proc.returncode != 0 or not proc.stdout.strip():
                return {}
            raw = json.loads(proc.stdout)
        except Exception:
            return {}

        grouped: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
        for item in raw.get("results", []):
            raw_path = str(item.get("path") or "").removeprefix("./")
            if "/" not in raw_path:
                continue
            uid, rel = raw_path.split("/", 1)
            grouped[uid].append({**item, "_rel_path": rel})
        return grouped


def _hints_for_bundle(
    raw_items: list[dict[str, Any]],
    hunks: list[CleanedHunk],
) -> list[SastHint]:
    hints: list[SastHint] = []
    for item in raw_items:
        rel = str(item["_rel_path"])
        start = int(item["start"]["line"])
        end = int(item["end"]["line"])
        if not any(
            h.file == rel and any(start <= line <= end for line in h.changed_head_lines)
            for h in hunks
        ):
            continue
        extra = item["extra"]
        cwe = extra.get("metadata", {}).get("cwe")
        if isinstance(cwe, list):
            cwe = cwe[0] if cwe else None
        hints.append(
            SastHint(
                file=rel,
                line_start=start,
                line_end=end,
                rule_id=item["check_id"],
                cwe_id=str(cwe).split(":")[0] if cwe else None,
                message=str(extra["message"]),
                severity=str(extra["severity"]),
            )
        )
    return sorted(hints, key=lambda h: (h.file, h.line_start, h.rule_id))


def _maybe_apply_line_offset(spec: CuratedSpec) -> CuratedSpec:
    """Prepend neutral comment lines to break the line_start==1 prior without altering hashes."""
    if (
        spec.source_name == "synthetic_rule_d"
        or not spec.before_code.strip()
        or not spec.after_code.strip()
        or spec.after_code.startswith("#!")
    ):
        return spec
    digest = hashlib.sha256(spec.uid.encode()).digest()
    if digest[0] % 10 >= 8:
        return spec
    offset = 4 + (digest[1] % 22)
    comment = "#" if spec.ext == "py" else "//"
    header = "".join(f"{comment} module context line {i + 1}\n" for i in range(offset))
    return replace(
        spec,
        before_code=header + spec.before_code,
        after_code=header + spec.after_code,
        expected_line=(spec.expected_line + offset) if spec.expected_line is not None else None,
        before_hash=spec.before_hash,
        after_hash=spec.after_hash,
    )


def _assemble_bundle(
    spec: CuratedSpec,
    settings: Settings,
    raw_sast: list[dict[str, Any]],
) -> ReviewBundle | None:
    diff = _make_unified_diff(spec.file_path, spec.before_code, spec.after_code)
    files = {spec.file_path: spec.after_code.rstrip() + "\n"}
    if spec.review_rules:
        files["REVIEW.md"] = spec.review_rules
    keep_commit = spec.role_hint == "D" or (
        hashlib.sha256((spec.uid + ":commit").encode()).digest()[0] % 10 >= 6
    )
    source = PRSource(
        context=PRContext(
            delivery_id=hashlib.sha256(spec.uid.encode()).hexdigest()[:24],
            action="opened",
            repo_full_name="dataset/curated",
            pr_number=1,
            base_sha=hashlib.sha256(spec.before_code.encode()).hexdigest(),
            head_sha=hashlib.sha256(spec.after_code.encode()).hexdigest(),
            pr_title=spec.commit_message[:120] if spec.commit_message and keep_commit else "PR change",
        ),
        diff=diff,
        files=files,
        context_files=dict(spec.context_files),
        review_rules=spec.review_rules or "",
        commit_subjects=[spec.commit_message.splitlines()[0][:120]]
        if spec.commit_message and keep_commit
        else [],
    )
    rules = source.review_rules or load_review_rules(source.files)
    hunks = clean_diff(source.diff, enforce_style=False)
    if not hunks:
        return None
    chunks = extract_context(
        hunks,
        source.files,
        neighbor_files=source.context_files,
        max_lines=settings.ast_max_lines,
    )
    hints = _hints_for_bundle(raw_sast, hunks)
    return ReviewBundle(
        context=source.context,
        hunks=hunks,
        ast_chunks=chunks,
        sast_hints=hints,
        depth_mode=route_depth(hunks),
        review_rules=rules,
        commit_subjects=source.commit_subjects,
        context_files=dict(source.context_files),
        original_chars=len(source.diff),
        cleaned_chars=sum(len(line.content) + 1 for h in hunks for line in h.lines),
        sast_status="completed",
    )


def _changed_span(bundle: ReviewBundle, expected_line: int | None = None) -> tuple[int, int, str]:
    hunk = bundle.hunks[0]
    additions = [line for line in hunk.lines if line.kind == "addition" and line.head_line is not None]
    if expected_line is not None:
        closest = min(
            additions or [line for line in hunk.lines if line.head_line is not None],
            key=lambda item: abs((item.head_line or hunk.line_start) - expected_line),
            default=None,
        )
        if closest and closest.head_line is not None:
            return closest.head_line, min(hunk.line_end, closest.head_line + 1), closest.content.strip()
    if additions:
        interesting = [
            line
            for line in additions
            if line.content.strip()
            and not line.content.strip().startswith(("//", "#", "/*", "*", "**", "{", "}"))
            and "copyright" not in line.content.lower()
        ]
        target_lines = interesting[:3] if interesting else additions[:3]
        start = min(line.head_line for line in target_lines if line.head_line is not None)
        end = max(line.head_line for line in target_lines if line.head_line is not None)
        snippet = " | ".join(line.content.strip() for line in target_lines[:2])
        snippet = re.sub(r"[\x00-\x1f]+", " ", snippet)
        return start, end, snippet[:140]
    return hunk.line_start, min(hunk.line_end, hunk.line_start + 2), ""


def _diff_guard_summary(before: str, after: str) -> str:
    added = [
        _json_safe_prose(line[1:], max_len=120)
        for line in difflib.unified_diff(before.splitlines(), after.splitlines(), n=1)
        if line.startswith("+") and not line.startswith("+++") and line[1:].strip()
    ]
    clean_added = [
        item for item in added if item and "copyright" not in item.lower() and not item.startswith(("//", "*", "/*"))
    ]
    if clean_added:
        return f"In-scope validation `{clean_added[0]}` guards the target condition, disproving the candidate claim."
    return "In-scope control flow validates bounds and inputs before use, disproving the candidate defect."


def _build_synthetic_role_c_d_specs(
    split_target: Literal["train", "val"],
    exclusion: ExclusionIndex,
) -> tuple[list[CuratedSpec], list[CuratedSpec]]:
    """Construct compact Role C (REVIEW.md) and Role D (caller contract) examples."""
    c_pos_raw: list[tuple[str, str, str, str, str, str, str]] = [
        (
            "py",
            "src/http_client.py",
            "1. All outbound requests calls must set an explicit numeric timeout= argument.\n",
            "import requests\n\ndef fetch_profile(url: str) -> dict:\n    return {'ok': True}\n",
            "import requests\n\ndef fetch_profile(url: str) -> dict:\n    return requests.get(url).json()\n",
            "REVIEW.md rule 1 requires explicit `timeout=` on all outbound `requests` calls; `requests.get(url)` omits `timeout`.",
            "    return requests.get(url, timeout=10).json()",
        ),
        (
            "py",
            "src/errors.py",
            "1. Never use bare `except:` blocks; catch specific exceptions and log context.\n",
            "def parse_int(raw: str) -> int:\n    return int(raw)\n",
            "def parse_int(raw: str) -> int:\n    try:\n        return int(raw)\n    except:\n        return 0\n",
            "REVIEW.md rule 1 forbids bare `except:` clauses that silently swallow unexpected failures.",
            "    except ValueError:\n        return 0",
        ),
        (
            "ts",
            "src/storage.ts",
            "1. Never call `JSON.parse` on external payloads outside a try/catch boundary.\n",
            "export function decodeEvent(raw: string): unknown {\n  return null;\n}\n",
            "export function decodeEvent(raw: string): unknown {\n  return JSON.parse(raw);\n}\n",
            "REVIEW.md rule 1 forbids unguarded `JSON.parse(raw)` on external payload strings without error handling.",
            "  try { return JSON.parse(raw); } catch { return null; }",
        ),
        (
            "go",
            "pkg/client.go",
            "1. Always check errors returned by `io.ReadAll` before decoding JSON.\n",
            "package pkg\n\nimport \"net/http\"\n\nfunc readBody(r *http.Response) []byte { return nil }\n",
            "package pkg\n\nimport (\n\t\"io\"\n\t\"net/http\"\n)\n\nfunc readBody(r *http.Response) []byte {\n\tbody, _ := io.ReadAll(r.Body)\n\treturn body\n}\n",
            "REVIEW.md rule 1 prohibits discarding the error return of `io.ReadAll(r.Body)` with `_`.",
            "\tbody, err := io.ReadAll(r.Body)\n\tif err != nil { return nil }\n\treturn body",
        ),
    ]
    c_neg_raw: list[tuple[str, str, str, str, str]] = [
        (
            "py",
            "src/http_ok.py",
            "1. All outbound requests calls must set an explicit numeric timeout= argument.\n",
            "import requests\n\ndef fetch_ok(url: str) -> dict:\n    return {}\n",
            "import requests\n\ndef fetch_ok(url: str) -> dict:\n    return requests.get(url, timeout=5.0).json()\n",
        ),
        (
            "ts",
            "src/storage_ok.ts",
            "1. Never call `JSON.parse` on external payloads outside a try/catch boundary.\n",
            "export function decodeSafe(raw: string): unknown {\n  return null;\n}\n",
            "export function decodeSafe(raw: string): unknown {\n  try {\n    return JSON.parse(raw);\n  } catch {\n    return null;\n  }\n}\n",
        ),
    ]
    d_pos_raw: list[tuple[str, str, str, str, dict[str, str], str, str, str]] = [
        (
            "py",
            "src/auth_token.py",
            "def parse_session(tok: str) -> str:\n    return tok.strip()\n",
            "def parse_session(tok: str) -> str | None:\n    cleaned = tok.strip()\n    return cleaned if cleaned else None\n",
            {
                "src/handler.py": (
                    "from src.auth_token import parse_session\n\n"
                    "def current_actor(tok: str) -> str:\n"
                    "    return parse_session(tok).upper()\n"
                )
            },
            "Return None from parse_session on blank tokens",
            "`parse_session` now returns `str | None`, breaking immediate caller `src/handler.py:current_actor` which calls `.upper()` unconditionally.",
            "def current_actor(tok: str) -> str:\n    actor = parse_session(tok)\n    if actor is None:\n        raise ValueError('missing token')\n    return actor.upper()",
        ),
        (
            "ts",
            "src/billing.ts",
            "export function computeTotalCents(units: number): number {\n  return units * 100;\n}\n",
            "export function computeTotalCents(units: number, taxBps: number): number {\n  return Math.round(units * 100 * (1 + taxBps / 10000));\n}\n",
            {
                "src/checkout.ts": (
                    "import { computeTotalCents } from './billing';\n\n"
                    "export function chargeOrder(qty: number): number {\n"
                    "  return computeTotalCents(qty);\n"
                    "}\n"
                )
            },
            "Require taxBps argument on computeTotalCents",
            "`computeTotalCents` now requires a second parameter `taxBps`, breaking existing caller `src/checkout.ts:chargeOrder(qty)` which passes only 1 argument.",
            "export function chargeOrder(qty: number, taxBps = 0): number {\n  return computeTotalCents(qty, taxBps);\n}",
        ),
        (
            "py",
            "src/repo_lookup.py",
            "def load_account(uid: int) -> dict[str, str]:\n    return {'id': str(uid)}\n",
            "def load_account(uid: int) -> tuple[dict[str, str], bool]:\n    return {'id': str(uid)}, True\n",
            {
                "src/routes.py": (
                    "from src.repo_lookup import load_account\n\n"
                    "def account_id(uid: int) -> str:\n"
                    "    return load_account(uid)['id']\n"
                )
            },
            "Return (account, active) tuple from load_account",
            "Changing `load_account` return type from `dict` to `tuple[dict, bool]` breaks caller `src/routes.py:account_id` subscripting `['id']` directly.",
            "def account_id(uid: int) -> str:\n    acct, _ = load_account(uid)\n    return acct['id']",
        ),
    ]

    positives: list[CuratedSpec] = []
    negatives: list[CuratedSpec] = []
    seed_offset = 0 if split_target == "train" else 100
    variants = (1, 2, 3, 4, 5, 6, 7) if split_target == "train" else (1, 2)

    for v in variants:
        for i, (ext, path, rules, before, after, msg, patch) in enumerate(c_pos_raw):
            suffix = f"\n# variant {seed_offset + v}\n" if ext == "py" else f"\n// variant {seed_offset + v}\n"
            b_var, a_var = before + suffix, after + suffix
            if exclusion.overlaps(codes=(b_var, a_var)):
                continue
            positives.append(
                CuratedSpec(
                    uid=f"rolec-{split_target}-pos-{v}-{i}",
                    source_name="synthetic_rule_d",
                    split_target=split_target,
                    file_path=path,
                    ext=ext,
                    before_code=b_var,
                    after_code=a_var,
                    vulnerable=True,
                    review_rules=rules,
                    reviewer_comment=msg,
                    mitigation=patch,
                    role_hint="C",
                )
            )
        for i, (ext, path, rules, before, after) in enumerate(c_neg_raw):
            suffix = f"\n# ok {seed_offset + v}\n" if ext == "py" else f"\n// ok {seed_offset + v}\n"
            b_var, a_var = before + suffix, after + suffix
            if exclusion.overlaps(codes=(b_var, a_var)):
                continue
            negatives.append(
                CuratedSpec(
                    uid=f"rolec-{split_target}-neg-{v}-{i}",
                    source_name="synthetic_rule_d",
                    split_target=split_target,
                    file_path=path,
                    ext=ext,
                    before_code=b_var,
                    after_code=a_var,
                    vulnerable=False,
                    review_rules=rules,
                    role_hint="C",
                )
            )
        for i, (ext, path, before, after, ctx, commit_msg, msg, patch) in enumerate(d_pos_raw):
            suffix = f"\n# caller {seed_offset + v}\n" if ext == "py" else f"\n// caller {seed_offset + v}\n"
            b_var, a_var = before + suffix, after + suffix
            if exclusion.overlaps(codes=(b_var, a_var)):
                continue
            positives.append(
                CuratedSpec(
                    uid=f"roled-{split_target}-pos-{v}-{i}",
                    source_name="synthetic_rule_d",
                    split_target=split_target,
                    file_path=path,
                    ext=ext,
                    before_code=b_var,
                    after_code=a_var,
                    vulnerable=True,
                    context_files=ctx,
                    commit_message=commit_msg,
                    reviewer_comment=msg,
                    mitigation=patch,
                    role_hint="D",
                )
            )
    return positives, negatives


def _json_safe_prose(text: str, max_len: int = 240) -> str:
    """Keep generated training prose free of quotes, backslashes, tabs, and trailing commas."""
    cleaned = re.sub(r"[\x00-\x1f\t\r\n]+", " ", text)
    cleaned = cleaned.replace("\\", "/").replace('"', "'").replace("```", "")
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" ,;")
    if len(cleaned) > max_len:
        cut = cleaned[:max_len].rsplit(" ", 1)[0]
        cleaned = (cut or cleaned[:max_len]).rstrip(" ,;")
    return cleaned


def _clean_mitigation(raw: str) -> str | None:
    lines: list[str] = []
    seen: set[str] = set()
    for entry in raw.splitlines():
        line = _json_safe_prose(entry, max_len=160)
        if not line or line.startswith("Phase:") or line in seen:
            continue
        seen.add(line)
        lines.append(line)
        if sum(len(x) + 1 for x in lines) >= 160 or len(lines) >= 2:
            break
    joined = _json_safe_prose(" ".join(lines), max_len=180)
    return joined or None


def _summarize_diff_fix(before: str, after: str) -> str | None:
    """Build a compact JSON-safe remediation note from the paired fix without raw multiline code."""
    added = [
        _json_safe_prose(line[1:], max_len=110)
        for line in difflib.unified_diff(after.splitlines(), before.splitlines(), n=1)
        if line.startswith("+") and not line.startswith("+++") and line[1:].strip()
    ]
    clean_added = [
        item for item in added
        if item and "copyright" not in item.lower() and not item.startswith(("//", "*", "/*"))
    ]
    if not clean_added:
        return None
    summary = f"Apply validation or fixed logic such as: {clean_added[0]}"
    return _json_safe_prose(summary, max_len=180) or None


def _candidate_from_spec(
    spec: CuratedSpec,
    bundle: ReviewBundle,
    *,
    role: Literal["A", "B", "C", "D"],
    rng: random.Random,
    noisy: bool = False,
) -> FinderCandidate:
    start, end, snippet = _changed_span(bundle, spec.expected_line)
    if noisy:
        start = max(bundle.hunks[0].line_start, start - 1)
        end = min(bundle.hunks[0].line_end, end + 1)
    category = "security" if role == "A" else ("compliance" if role == "C" else "logic")
    parts: list[str] = []
    if spec.cwe_id and spec.cwe_name:
        parts.append(f"{spec.cwe_id} ({spec.cwe_name}):")
    elif spec.cwe_id:
        parts.append(f"{spec.cwe_id} issue:")
    if spec.reviewer_comment:
        parts.append(strip_cve_trivia(spec.reviewer_comment)[:220])
    elif spec.commit_message:
        parts.append(strip_cve_trivia(spec.commit_message.splitlines()[0])[:180])
    elif spec.cwe_description:
        parts.append(strip_cve_trivia(spec.cwe_description)[:180])
    if snippet:
        parts.append(f"Lines {start}-{end}: `{snippet}`.")

    reasoning = " ".join(parts).strip() or f"Defect detected at lines {start}-{end} in {spec.file_path}."
    if noisy:
        reasoning = f"Potential defect near {spec.file_path}:{start}-{end}: {snippet or 'suspicious construct'}."
    reasoning = _json_safe_prose(reasoning, max_len=360)

    patch = _clean_mitigation(spec.mitigation) if spec.mitigation else None
    if not patch and spec.before_code and spec.before_code != spec.after_code and spec.vulnerable:
        patch = _summarize_diff_fix(spec.before_code, spec.after_code)
    if patch:
        patch = _json_safe_prose(patch, max_len=180)

    conf = rng.randint(56, 74) if noisy else rng.randint(84, 95)
    sev: Literal["important", "nit"] = "nit" if role == "C" and "nit" in reasoning.lower() else "important"
    return FinderCandidate(
        file=bundle.hunks[0].file,
        line_start=start,
        line_end=max(start, end),
        finding_id="f-1",
        source_agent=role,
        category=category,
        cwe_id=spec.cwe_id if role == "A" else None,
        severity=sev,
        confidence=conf,
        reasoning=reasoning[:500],
        suggested_patch=patch,
    )


ADJACENT_CWES: dict[str, str] = {
    "CWE-190": "CWE-125",
    "CWE-787": "CWE-119",
    "CWE-125": "CWE-119",
    "CWE-476": "CWE-20",
    "CWE-416": "CWE-415",
    "CWE-401": "CWE-416",
    "CWE-89": "CWE-20",
    "CWE-79": "CWE-94",
    "CWE-94": "CWE-20",
}


def _build_finder_oracle_job(
    spec: CuratedSpec,
    bundle: ReviewBundle,
    cand: FinderCandidate,
) -> dict[str, Any]:
    diff_snippet = "\n".join(
        line.content if line.kind == "context" else f"{'+' if line.kind == 'addition' else '-'}{line.content}"
        for line in bundle.hunks[0].lines[:45]
    )
    mech = strip_cve_trivia(spec.commit_message or spec.cwe_description or spec.reviewer_comment)[:220]
    prompt = (
        "Generate JSON with keys `reasoning` and `suggested_patch` for a code review training sample.\n"
        f"File: {bundle.hunks[0].file}, Lines: {cand.line_start}-{cand.line_end}\n"
        f"Ground-truth weakness: {cand.cwe_id or cand.category} ({spec.cwe_name or 'code defect'})\n"
        f"Technical hint: {mech}\n"
        "Rules: (1) Explain in 1-2 crisp sentences WHY the visible code at those lines has this bug, "
        "naming only real variables/functions in the diff. (2) NEVER mention CVE numbers, product names, or "
        "version histories (e.g., never write 'before X.Y'). (3) Keep `reasoning` under 260 chars and "
        "`suggested_patch` a concise 1-sentence remediation under 160 chars without backslashes or quotes.\n\n"
        f"Diff:\n{diff_snippet[:3500]}\n\nCode:\n{spec.after_code[:3500]}"
    )
    return {"cache_key": f"finder:{spec.uid}", "kind": "finder", "oracle_prompt": prompt}


def _build_verifier_oracle_job(
    spec: CuratedSpec,
    bundle: ReviewBundle,
    cand: FinderCandidate,
    target_verdict: Literal["confirmed", "refuted", "uncertain"],
) -> dict[str, Any]:
    diff_snippet = "\n".join(
        f"{'+' if line.kind == 'addition' else ('-' if line.kind == 'deletion' else ' ')}{line.content}"
        for line in bundle.hunks[0].lines[:45]
    )
    mech = strip_cve_trivia(spec.commit_message or spec.cwe_description or spec.reviewer_comment)[:200]
    if target_verdict == "confirmed":
        prompt = (
            "Generate JSON `{\"explanation\": \"...\"}` (under 260 chars, no backslashes or quotes).\n"
            f"Ground-truth audit verdict: CONFIRMED real defect ({spec.cwe_id or cand.category}; context: {mech}). "
            "Do NOT claim the candidate is incorrect or the code is safe. State concisely in 1-2 technical sentences "
            "the exact missing check, unchecked bound/null pointer, or unsafe sink present in scope.\n"
            f"Candidate claim: {cand.cwe_id or cand.category} at {cand.file}:{cand.line_start}-{cand.line_end} — {cand.reasoning}\n\n"
            f"Diff:\n{diff_snippet[:3200]}\n\nCode under review:\n{spec.after_code[:3200]}"
        )
        return {
            "cache_key": f"verifier:{spec.uid}:{target_verdict}",
            "kind": "verifier",
            "verdict": target_verdict,
            "oracle_prompt": prompt,
        }
    if target_verdict == "refuted":
        rule = (
            "Ground-truth verdict: REFUTED (the code under review is SAFE / PATCHED). "
            "Explain in 1-2 concise technical sentences WHY the candidate bug claim is false against the "
            "actual after-code: cite the specific guard check (`if`), bounds check, sanitization, or safe call "
            "present in scope. Never write CVE numbers or boilerplate."
        )
    else:
        rule = (
            "Ground-truth verdict: UNCERTAIN. Name in 1 concise sentence the exact unshown helper function "
            "or caller invariant outside scope whose implementation is required to confirm or refute this claim."
        )
    prompt = (
        "Generate JSON `{\"refutation_attempt\": \"...\"}` (under 280 chars, no backslashes or quotes).\n"
        f"{rule}\n"
        f"Candidate claim: {cand.cwe_id or cand.category} at {cand.file}:{cand.line_start}-{cand.line_end} — {cand.reasoning}\n\n"
        f"Diff:\n{diff_snippet[:3200]}\n\nCode under review:\n{spec.after_code[:3200]}"
    )
    return {
        "cache_key": f"verifier:{spec.uid}:{target_verdict}",
        "kind": "verifier",
        "verdict": target_verdict,
        "oracle_prompt": prompt,
    }


def _format_finder_record(
    spec: CuratedSpec,
    bundle: ReviewBundle,
    role: Literal["A", "B", "C", "D"],
    rng: random.Random,
    oracle_cache: dict[str, dict[str, str]] | None = None,
) -> dict[str, Any] | None:
    prefix = build_shared_prefix(bundle)
    suffix = build_finder_suffix(role, bundle.sast_hints if role == "A" else None)
    prompt = prefix + suffix
    if len(prompt) > MAX_PROMPT_CHARS:
        return None

    if not spec.vulnerable:
        output = FinderOutput(findings=[])
    else:
        cand = _candidate_from_spec(spec, bundle, role=role, rng=rng, noisy=False)
        if oracle_cache and (cached := oracle_cache.get(f"finder:{spec.uid}")):
            cand = cand.model_copy(
                update={
                    "reasoning": _json_safe_prose(cached["reasoning"], max_len=360),
                    "suggested_patch": _json_safe_prose(cached.get("suggested_patch") or "", max_len=180)
                    or cand.suggested_patch,
                }
            )
        output = FinderOutput(findings=[cand])
    assistant_json = output.model_dump_json()
    FinderOutput.model_validate_json(assistant_json)
    return {
        "uid": spec.uid,
        "task": "finder",
        "source": spec.source_name,
        "role": role,
        "ext": spec.ext,
        "clean": not spec.vulnerable,
        "cwe_id": spec.cwe_id,
        "commit_sha": spec.commit_sha,
        "cve_id": spec.cve_id,
        "normalized_code_hash": spec.after_hash,
        "before_code_hash": spec.before_hash or None,
        "messages": [
            {"role": "user", "content": prompt},
            {"role": "assistant", "content": assistant_json},
        ],
    }


def _format_verifier_record(
    spec: CuratedSpec,
    bundle: ReviewBundle,
    target_verdict: Literal["confirmed", "refuted", "uncertain"],
    rng: random.Random,
    oracle_cache: dict[str, dict[str, str]] | None = None,
) -> dict[str, Any] | None:
    if target_verdict == "refuted":
        fp_role: Literal["A", "B"] = "A" if spec.cwe_id else ("B" if int.from_bytes(hashlib.sha256(spec.uid.encode()).digest()[:1], "big") % 5 == 0 else "A")
        app_cwes = ("CWE-78", "CWE-79", "CWE-89", "CWE-502", "CWE-20", "CWE-22")
        sys_cwes = ("CWE-125", "CWE-190", "CWE-416", "CWE-264", "CWE-476", "CWE-20")
        cwe_pool = sys_cwes if spec.ext in {"c", "cpp"} else app_cwes
        fallback_cwe = cwe_pool[int.from_bytes(hashlib.sha256(spec.uid.encode()).digest()[:2], "big") % len(cwe_pool)]
        noisy_fp = _candidate_from_spec(
            replace(
                spec,
                vulnerable=True,
                cwe_id=spec.cwe_id or fallback_cwe,
                cwe_name=spec.cwe_name,
                commit_message=spec.commit_message or "Potential unvalidated state before patch",
                reviewer_comment="",
            ),
            bundle,
            role=fp_role,
            rng=rng,
            noisy=False,
        )
        candidate = noisy_fp.model_copy(update={"confidence": rng.randint(76, 94)})
        refutation = (
            _diff_guard_summary(spec.before_code, spec.after_code)
            if spec.paired_before_vulnerable
            else f"In-scope validation protects the operation near {bundle.hunks[0].file}:{candidate.line_start}."
        )
        if oracle_cache and (cached := oracle_cache.get(f"verifier:{spec.uid}:refuted")):
            if is_valid_verifier_prose("refuted", cached["refutation_attempt"]):
                refutation = cached["refutation_attempt"]
        ver = VerifierOutput(
            finding_id=candidate.finding_id,
            verdict="refuted",
            refutation_attempt=_json_safe_prose(refutation, max_len=420),
            calibrated_confidence=rng.randint(6, 22),
            severity=candidate.severity,
            pre_existing=False,
        )
    elif target_verdict == "confirmed":
        noisy_in = rng.random() < 0.15
        candidate = _candidate_from_spec(spec, bundle, role=spec.role_hint, rng=rng, noisy=noisy_in)
        _, _, snippet = _changed_span(bundle, spec.expected_line)
        why = (
            f"Refutation fails: `{snippet or bundle.hunks[0].file}` lacks in-scope bounds or null validation "
            f"before reaching the operation ({spec.cwe_id or 'defect'})."
        )
        if oracle_cache and (cached := oracle_cache.get(f"verifier:{spec.uid}:confirmed")):
            if is_valid_verifier_prose("confirmed", cached["refutation_attempt"]):
                why = cached["refutation_attempt"]
        ver = VerifierOutput(
            finding_id=candidate.finding_id,
            verdict="confirmed",
            refutation_attempt=_json_safe_prose(why, max_len=420),
            calibrated_confidence=rng.randint(85, 96),
            severity=candidate.severity,
            pre_existing=False,
        )
    else:
        candidate = _candidate_from_spec(spec, bundle, role=spec.role_hint, rng=rng, noisy=True)
        why_unc = (
            f"Safety depends on an unshown helper or caller outside {bundle.hunks[0].file}; "
            "local scope neither proves nor refutes the issue."
        )
        if oracle_cache and (cached := oracle_cache.get(f"verifier:{spec.uid}:uncertain")):
            why_unc = cached["refutation_attempt"]
        ver = VerifierOutput(
            finding_id=candidate.finding_id,
            verdict="uncertain",
            refutation_attempt=_json_safe_prose(why_unc, max_len=420),
            calibrated_confidence=rng.randint(52, 68),
            severity=candidate.severity,
            pre_existing=False,
        )

    prompt = build_verifier_prompt(bundle, candidate)
    if len(prompt) > MAX_PROMPT_CHARS:
        return None
    assistant_json = ver.model_dump_json()
    VerifierOutput.model_validate_json(assistant_json)
    return {
        "uid": f"{spec.uid}:{target_verdict}",
        "task": "verifier",
        "source": spec.source_name,
        "verdict": target_verdict,
        "cwe_id": spec.cwe_id,
        "commit_sha": spec.commit_sha,
        "cve_id": spec.cve_id,
        "normalized_code_hash": spec.after_hash,
        "before_code_hash": spec.before_hash or None,
        "messages": [
            {"role": "user", "content": prompt},
            {"role": "assistant", "content": assistant_json},
        ],
    }


def _take_unique(
    pool: list[CuratedSpec],
    limit: int,
    used_hashes: set[str],
    used_commits: set[str],
) -> list[CuratedSpec]:
    taken: list[CuratedSpec] = []
    for spec in pool:
        if len(taken) >= limit:
            break
        if spec.after_hash in used_hashes or (spec.before_hash and spec.before_hash in used_hashes):
            continue
        if spec.commit_sha and spec.commit_sha in used_commits and spec.source_name != "primevul_paired":
            continue
        used_hashes.add(spec.after_hash)
        if spec.before_hash:
            used_hashes.add(spec.before_hash)
        taken.append(spec)
    return taken


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def build_datasets(
    *,
    out_dir: Path = DATA_DIR,
    cache_dir: Path = CACHE_DIR,
    heldout_path: Path = HELDOUT_PATH,
    reviewbench_dir: Path = REVIEWBENCH_DIR,
    summary_path: Path = DEFAULT_SUMMARY_PATH,
    seed: int = 42,
    use_teacher: bool = False,
    use_oracle_modal: bool = False,
    oracle_cache_path: Path = ORACLE_CACHE_PATH,
    teacher_config: TeacherConfig | None = None,
) -> dict[str, Any]:
    rng = random.Random(seed)
    settings = Settings(_env_file=None)
    if not summary_path.exists() and DEFAULT_BASELINE_ERRORS.exists():
        mine_errors(DEFAULT_BASELINE_ERRORS, DEFAULT_SINGLE_ERRORS, summary_path)
    cwe_weights: dict[str, float] = {}
    if summary_path.exists():
        cwe_weights = json.loads(summary_path.read_text(encoding="utf-8")).get("cwe_priority_weights") or {}

    exclusion = ExclusionIndex.from_benchmarks(heldout_path, reviewbench_dir)
    prime_tr_v, prime_tr_s = load_primevul_specs("train", exclusion, cwe_weights=cwe_weights, cache_dir=cache_dir)
    prime_va_v, prime_va_s = load_primevul_specs("val", exclusion, cwe_weights=cwe_weights, cache_dir=cache_dir)
    mah_tr_v, mah_tr_s = load_mahdin70_specs("train", exclusion, cwe_weights=cwe_weights, cache_dir=cache_dir)
    mah_va_v, mah_va_s = load_mahdin70_specs("val", exclusion, cwe_weights=cwe_weights, cache_dir=cache_dir)
    cve_tr_v, cve_tr_s, cve_va_v, cve_va_s = load_cvefixes_specs(exclusion, cwe_weights=cwe_weights, cache_dir=cache_dir)
    cs_tr_v, cs_tr_s = load_code_security_specs("train", exclusion, cwe_weights=cwe_weights, cache_dir=cache_dir)
    cs_va_v, cs_va_s = load_code_security_specs("val", exclusion, cwe_weights=cwe_weights, cache_dir=cache_dir)
    gh_tr_v, gh_tr_s = load_github_codereview_specs("train", exclusion, cache_dir=cache_dir)
    gh_va_v, gh_va_s = load_github_codereview_specs("val", exclusion, cache_dir=cache_dir)
    syn_tr_v, syn_tr_s = _build_synthetic_role_c_d_specs("train", exclusion)
    syn_va_v, syn_va_s = _build_synthetic_role_c_d_specs("val", exclusion)

    # Disjoint selection across train vs val splits (val consumes held-out commits/hashes first).
    used_train_hashes: set[str] = set()
    used_val_hashes: set[str] = set()
    used_commits_split: set[str] = set()

    val_specs_finder_pos = (
        _take_unique(cve_va_v, 24, used_val_hashes, used_commits_split)
        + _take_unique(mah_va_v, 20, used_val_hashes, used_commits_split)
        + _take_unique(prime_va_v, 18, used_val_hashes, used_commits_split)
        + _take_unique(cs_va_v, 10, used_val_hashes, used_commits_split)
        + _take_unique([s for s in gh_va_v if s.role_hint == "B"], 4, used_val_hashes, used_commits_split)
        + _take_unique(syn_va_v, 4, used_val_hashes, used_commits_split)
    )
    val_specs_finder_neg = (
        _take_unique(prime_va_s, 18, used_val_hashes, used_commits_split)
        + _take_unique(gh_va_s, 16, used_val_hashes, used_commits_split)
        + _take_unique(mah_va_s, 10, used_val_hashes, used_commits_split)
        + _take_unique(cve_va_s, 10, used_val_hashes, used_commits_split)
        + _take_unique(cs_va_s, 6, used_val_hashes, used_commits_split)
        + _take_unique(syn_va_s, 4, used_val_hashes, used_commits_split)
    )
    val_ver_conf = (
        _take_unique(prime_va_v, 28, used_val_hashes, used_commits_split)
        + _take_unique(cve_va_v, 16, used_val_hashes, used_commits_split)
        + _take_unique(mah_va_v, 12, used_val_hashes, used_commits_split)
    )
    val_ver_ref = (
        _take_unique(prime_va_s, 26, used_val_hashes, used_commits_split)
        + _take_unique(cve_va_s, 14, used_val_hashes, used_commits_split)
        + _take_unique(gh_va_s, 12, used_val_hashes, used_commits_split)
        + _take_unique(cs_va_s + mah_va_s, 10, used_val_hashes, used_commits_split)
    )
    val_ver_unc = _take_unique(cve_va_v + prime_va_v, 12, used_val_hashes, used_commits_split)

    # Ensure val hashes and commits are strictly blocked from entering train splits.
    for sp in (
        val_specs_finder_pos
        + val_specs_finder_neg
        + val_ver_conf
        + val_ver_ref
        + val_ver_unc
    ):
        used_train_hashes.add(sp.after_hash)
        if sp.before_hash:
            used_train_hashes.add(sp.before_hash)
        if sp.commit_sha:
            used_commits_split.add(sp.commit_sha)

    gh_tr_sec = [s for s in gh_tr_v if s.role_hint == "A"]
    gh_tr_bug = [s for s in gh_tr_v if s.role_hint == "B"]
    # Balance C (src/module.c) positives and negatives closely (~49% clean inside src/module.c)
    # so the model must inspect code/diff direction rather than filename priors.
    tr_finder_pos = (
        _take_unique(syn_tr_v, 48, used_train_hashes, used_commits_split)
        + _take_unique(gh_tr_bug, 55, used_train_hashes, used_commits_split)
        + _take_unique(gh_tr_sec, 40, used_train_hashes, used_commits_split)
        + _take_unique(cs_tr_v, 70, used_train_hashes, used_commits_split)
        + _take_unique(prime_tr_v, 150, used_train_hashes, used_commits_split)
        + _take_unique(mah_tr_v, 125, used_train_hashes, used_commits_split)
        + _take_unique(cve_tr_v, 210, used_train_hashes, used_commits_split)
    )
    tr_finder_neg = (
        _take_unique(prime_tr_s, 155, used_train_hashes, used_commits_split)
        + _take_unique(mah_tr_s, 125, used_train_hashes, used_commits_split)
        + _take_unique(cs_tr_s, 70, used_train_hashes, used_commits_split)
        + _take_unique(cve_tr_s, 110, used_train_hashes, used_commits_split)
        + _take_unique(gh_tr_s, 110, used_train_hashes, used_commits_split)
        + _take_unique(syn_tr_s, 14, used_train_hashes, used_commits_split)
    )

    tr_ver_conf = (
        _take_unique(prime_tr_v, 195, used_train_hashes, used_commits_split)
        + _take_unique(cve_tr_v, 120, used_train_hashes, used_commits_split)
        + _take_unique(mah_tr_v, 105, used_train_hashes, used_commits_split)
        + _take_unique(cs_tr_v + gh_tr_bug, 50, used_train_hashes, used_commits_split)
    )
    tr_ver_ref = (
        _take_unique(prime_tr_s, 215, used_train_hashes, used_commits_split)
        + _take_unique(cve_tr_s, 115, used_train_hashes, used_commits_split)
        + _take_unique(cs_tr_s, 115, used_train_hashes, used_commits_split)
        + _take_unique(gh_tr_s, 80, used_train_hashes, used_commits_split)
        + _take_unique(mah_tr_s, 75, used_train_hashes, used_commits_split)
    )
    tr_ver_unc = _take_unique(cve_tr_v + prime_tr_v, 115, used_train_hashes, used_commits_split)

    val_specs_finder_pos = [_maybe_apply_line_offset(s) for s in val_specs_finder_pos]
    val_specs_finder_neg = [_maybe_apply_line_offset(s) for s in val_specs_finder_neg]
    val_ver_conf = [_maybe_apply_line_offset(s) for s in val_ver_conf]
    val_ver_ref = [_maybe_apply_line_offset(s) for s in val_ver_ref]
    val_ver_unc = [_maybe_apply_line_offset(s) for s in val_ver_unc]
    tr_finder_pos = [_maybe_apply_line_offset(s) for s in tr_finder_pos]
    tr_finder_neg = [_maybe_apply_line_offset(s) for s in tr_finder_neg]
    tr_ver_ref = [_maybe_apply_line_offset(s) for s in tr_ver_ref]
    tr_ver_conf = [_maybe_apply_line_offset(s) for s in tr_ver_conf]
    tr_ver_unc = [_maybe_apply_line_offset(s) for s in tr_ver_unc]

    all_specs = (
        val_specs_finder_pos
        + val_specs_finder_neg
        + val_ver_conf
        + val_ver_ref
        + val_ver_unc
        + tr_finder_pos
        + tr_finder_neg
        + tr_ver_ref
        + tr_ver_conf
        + tr_ver_unc
    )
    raw_sast_map = _batch_semgrep_scan(all_specs, settings.semgrep_rules_path)
    bundles = {
        sp.uid: b
        for sp in all_specs
        if (b := _assemble_bundle(sp, settings, raw_sast_map.get(sp.uid, []))) is not None
    }

    oracle_cache: dict[str, dict[str, str]] = {}
    if oracle_cache_path.exists():
        oracle_cache = json.loads(oracle_cache_path.read_text(encoding="utf-8"))

    if use_oracle_modal:
        oracle_jobs: list[dict[str, Any]] = []
        for sp in val_specs_finder_pos + tr_finder_pos:
            if (b := bundles.get(sp.uid)) is not None:
                cand = _candidate_from_spec(sp, b, role=sp.role_hint, rng=random.Random(seed), noisy=False)
                oracle_jobs.append(_build_finder_oracle_job(sp, b, cand))
        for pool, verdict in (
            (val_ver_conf + tr_ver_conf, "confirmed"),
            (val_ver_ref + tr_ver_ref, "refuted"),
            (val_ver_unc + tr_ver_unc, "uncertain"),
        ):
            for sp in pool:
                if (b := bundles.get(sp.uid)) is not None:
                    cand = _candidate_from_spec(sp, b, role=sp.role_hint, rng=random.Random(seed), noisy=False)
                    oracle_jobs.append(_build_verifier_oracle_job(sp, b, cand, verdict))
        oracle_cache = populate_oracle_cache(oracle_jobs, cache_path=oracle_cache_path)

    # Build Finder records and rebalance clean fraction to ~44% (strictly within 35-45%).
    def assemble_finder(pos_pool: list[CuratedSpec], neg_pool: list[CuratedSpec], target_pos: int, target_neg: int) -> list[dict[str, Any]]:
        pos_rows: list[dict[str, Any]] = []
        for sp in pos_pool:
            if (b := bundles.get(sp.uid)) is not None:
                if rec := _format_finder_record(sp, b, sp.role_hint, rng, oracle_cache):
                    pos_rows.append(rec)
            if len(pos_rows) >= target_pos:
                break
        neg_rows: list[dict[str, Any]] = []
        for sp in neg_pool:
            if (b := bundles.get(sp.uid)) is not None:
                role: Literal["A", "B", "C", "D"] = sp.role_hint if sp.role_hint in {"B", "C", "D"} else "A"
                if rec := _format_finder_record(sp, b, role, rng, oracle_cache):
                    neg_rows.append(rec)
            if len(neg_rows) >= target_neg:
                break
        desired_neg = min(len(neg_rows), round(len(pos_rows) * 44 / 56))
        combined = pos_rows + neg_rows[:desired_neg]
        rng.shuffle(combined)
        return combined

    def assemble_verifier(
        conf_pool: list[CuratedSpec],
        ref_pool: list[CuratedSpec],
        unc_pool: list[CuratedSpec],
        target_conf: int,
        target_ref: int,
        target_unc: int,
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for pool, verdict, lim in (
            (conf_pool, "confirmed", target_conf),
            (ref_pool, "refuted", target_ref),
            (unc_pool, "uncertain", target_unc),
        ):
            kept = 0
            for sp in pool:
                if (b := bundles.get(sp.uid)) is not None:
                    if rec := _format_verifier_record(sp, b, verdict, rng, oracle_cache):
                        rows.append(rec)
                        kept += 1
                if kept >= lim:
                    break
        rng.shuffle(rows)
        return rows

    finder_train = assemble_finder(tr_finder_pos, tr_finder_neg, 695, 550)
    finder_val = assemble_finder(val_specs_finder_pos, val_specs_finder_neg, 78, 62)
    verifier_train = assemble_verifier(tr_ver_conf, tr_ver_ref, tr_ver_unc, 450, 530, 110)
    verifier_val = assemble_verifier(val_ver_conf, val_ver_ref, val_ver_unc, 52, 58, 12)

    active_teacher = teacher_config or (detect_teacher_config() if use_teacher else None)
    if use_teacher and active_teacher is not None:
        with httpx.Client() as client:
            finder_train = [
                r if r["clean"] else refine_row_with_teacher(client, active_teacher, r)
                for r in finder_train
            ]
            verifier_train = [refine_row_with_teacher(client, active_teacher, r) for r in verifier_train]

    _write_jsonl(out_dir / "finder_train.jsonl", finder_train)
    _write_jsonl(out_dir / "finder_val.jsonl", finder_val)
    _write_jsonl(out_dir / "verifier_train.jsonl", verifier_train)
    _write_jsonl(out_dir / "verifier_val.jsonl", verifier_val)

    clean_ratio = sum(1 for r in finder_train if r["clean"]) / max(1, len(finder_train))
    if not 0.35 <= clean_ratio <= 0.45:
        raise ValueError(f"Finder clean ratio {clean_ratio:.3f} outside 0.35-0.45")

    manifest = {
        "finder_train": len(finder_train),
        "finder_val": len(finder_val),
        "finder_clean_ratio": round(clean_ratio, 4),
        "finder_sources": dict(collections.Counter(r["source"] for r in finder_train)),
        "finder_roles": dict(collections.Counter(r["role"] for r in finder_train)),
        "finder_exts": dict(collections.Counter(r["ext"] for r in finder_train)),
        "verifier_train": len(verifier_train),
        "verifier_val": len(verifier_val),
        "verifier_verdicts": dict(collections.Counter(r["verdict"] for r in verifier_train)),
        "verifier_sources": dict(collections.Counter(r["source"] for r in verifier_train)),
    }
    (out_dir / "dataset_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=DATA_DIR)
    parser.add_argument("--cache-dir", type=Path, default=CACHE_DIR)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--oracle-modal", action="store_true")
    parser.add_argument("--teacher", action="store_true")
    parser.add_argument("--teacher-url", type=str, default=None)
    parser.add_argument("--teacher-model", type=str, default=None)
    parser.add_argument("--teacher-api-key-env", type=str, default=None)
    args = parser.parse_args()
    teacher_cfg = (
        detect_teacher_config(
            url=args.teacher_url,
            model=args.teacher_model,
            api_key_env=args.teacher_api_key_env,
        )
        if args.teacher
        else None
    )
    manifest = build_datasets(
        out_dir=args.out_dir,
        cache_dir=args.cache_dir,
        seed=args.seed,
        use_teacher=args.teacher,
        use_oracle_modal=args.oracle_modal,
        teacher_config=teacher_cfg,
    )
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
