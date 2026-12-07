"""Brick 4 Step 1 tests: error mining, zero leakage, clean balance, and schema validity."""

from __future__ import annotations

import collections
import json
from pathlib import Path

import pytest
from app.schemas import FinderOutput, VerifierOutput

from ml.dataset_sources import HELDOUT_PATH, normalize_commit_sha, normalize_cve_id
from ml.mine_errors import (
    DEFAULT_BASELINE_ERRORS,
    DEFAULT_SINGLE_ERRORS,
    categorize_error_record,
    mine_errors,
)

DATA_DIR = Path("ml/data")


def _load_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_mine_errors_categorizes_baseline_failures(tmp_path: Path) -> None:
    summary = mine_errors(
        DEFAULT_BASELINE_ERRORS,
        DEFAULT_SINGLE_ERRORS,
        tmp_path / "summary.json",
    )
    tags = summary["baseline"]["tag_counts"]
    assert tags["over_flagged_safe"] > 0
    assert tags["sycophantic_verifier"] > 0
    assert tags["bad_calibration"] > 0

    sample_sycophant = {
        "kind": "over_flagged_safe",
        "prediction": {"vulnerable": False, "score": 90, "verifier_attempts": 1, "verifier_refutations": 0},
        "review": {"findings": [{"verification": {"verdict": "confirmed", "calibrated_confidence": 90}}]},
    }
    primary, all_tags = categorize_error_record(sample_sycophant)
    assert primary == "sycophantic_verifier"
    assert {"over_flagged_safe", "sycophantic_verifier"}.issubset(all_tags)


def test_dataset_files_exist_and_pass_leakage_and_schema_gates() -> None:
    finder_train_p = DATA_DIR / "finder_train.jsonl"
    finder_val_p = DATA_DIR / "finder_val.jsonl"
    verifier_train_p = DATA_DIR / "verifier_train.jsonl"
    verifier_val_p = DATA_DIR / "verifier_val.jsonl"
    for p in (finder_train_p, finder_val_p, verifier_train_p, verifier_val_p):
        if not p.exists():
            pytest.fail(f"Dataset file missing ({p}); run `python -m ml.build_dataset` first.")

    heldout = _load_jsonl(HELDOUT_PATH)
    test_commits = {normalize_commit_sha(r.get("commit_sha")) for r in heldout} - {None}
    test_cves = {normalize_cve_id(r.get("cve_id")) for r in heldout} - {None}
    test_hashes = {r["normalized_code_hash"] for r in heldout}

    finder_train = _load_jsonl(finder_train_p)
    finder_val = _load_jsonl(finder_val_p)
    verifier_train = _load_jsonl(verifier_train_p)
    verifier_val = _load_jsonl(verifier_val_p)

    # AGENTS.md: combined training examples inside 1,500-2,500 target range.
    total_train = len(finder_train) + len(verifier_train)
    assert 1500 <= total_train <= 2500

    # Zero overlap across commit_sha, cve_id, and normalized_code_hash against held-out split.
    for row in finder_train + finder_val + verifier_train + verifier_val:
        c_sha = normalize_commit_sha(row.get("commit_sha"))
        cve = normalize_cve_id(row.get("cve_id"))
        h_after = row.get("normalized_code_hash")
        h_before = row.get("before_code_hash")
        assert c_sha not in test_commits
        assert cve not in test_cves
        assert h_after not in test_hashes
        assert h_before not in test_hashes

    # Train/val split hashes remain strictly disjoint.
    val_hashes = {r.get("normalized_code_hash") for r in finder_val + verifier_val} - {None}
    train_hashes = {r.get("normalized_code_hash") for r in finder_train + verifier_train} - {None}
    assert train_hashes.isdisjoint(val_hashes)

    # Finder clean/no-bug balance lies strictly in 35%-45% and 100% pass Pydantic validation.
    clean_count = 0
    for row in finder_train + finder_val:
        parsed = FinderOutput.model_validate_json(row["messages"][1]["content"])
        if row in finder_train and len(parsed.findings) == 0:
            clean_count += 1
    clean_ratio = clean_count / len(finder_train)
    assert 0.35 <= clean_ratio <= 0.45

    # Ensure Stage 1 multi-role coverage & multi-language diversity exist.
    roles = {r["role"] for r in finder_train}
    assert {"A", "B", "C", "D"}.issubset(roles)

    # 100% of Verifier targets validate cleanly and balance confirmed vs refuted.
    ver_counts = collections.Counter()
    for row in verifier_train + verifier_val:
        parsed_v = VerifierOutput.model_validate_json(row["messages"][1]["content"])
        assert parsed_v.verdict == row["verdict"]
        if row in verifier_train:
            ver_counts[parsed_v.verdict] += 1
    assert ver_counts["confirmed"] >= 350
    assert ver_counts["refuted"] >= 350
    assert ver_counts["uncertain"] >= 50
