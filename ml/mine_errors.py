"""Mine Brick 2 base-model evaluation errors to guide Brick 4 LoRA curation."""

from __future__ import annotations

import argparse
import collections
import json
from pathlib import Path
from typing import Any

DEFAULT_BASELINE_ERRORS = Path("evaluation/results/baseline_errors.jsonl")
DEFAULT_SINGLE_ERRORS = Path("evaluation/results/single_agent_errors.jsonl")
DEFAULT_SUMMARY_OUT = Path("ml/artifacts/mined_error_summary.json")


def _extract_verdicts_and_confidences(record: dict[str, Any]) -> list[tuple[str, int]]:
    review = record.get("review") or {}
    findings = review.get("findings") or []
    out: list[tuple[str, int]] = []
    for item in findings:
        ver = item.get("verification") or {}
        verdict = str(ver.get("verdict") or "")
        conf = ver.get("calibrated_confidence")
        if verdict and isinstance(conf, int):
            out.append((verdict, conf))
    return out


def categorize_error_record(record: dict[str, Any]) -> tuple[str, list[str]]:
    """Classify an evaluation error into primary failure bucket plus diagnostic tags."""
    raw_kind = str(record.get("kind") or "")
    pred = record.get("prediction") or {}
    vulnerable = bool(pred.get("vulnerable"))
    attempts = int(pred.get("verifier_attempts") or 0)
    refutations = int(pred.get("verifier_refutations") or 0)
    score = int(pred.get("score") or 0)
    verdicts = _extract_verdicts_and_confidences(record)

    if raw_kind == "runtime_error" or (pred.get("errors") and score == 0 and attempts == 0):
        return "runtime_error", ["runtime_error"]

    if not vulnerable:
        tags = ["over_flagged_safe"]
        is_sycophantic = attempts > 0 and (
            score >= 80
            or any(v == "confirmed" for v, _ in verdicts)
            or refutations < attempts
        )
        if is_sycophantic:
            tags.append("sycophantic_verifier")
            return "sycophantic_verifier", tags
        return "over_flagged_safe", tags

    if raw_kind == "bad_calibration" or score < 80:
        return "bad_calibration", ["bad_calibration"]
    if raw_kind == "wrong_cwe":
        return "wrong_cwe", ["wrong_cwe"]
    return raw_kind or "bad_calibration", [raw_kind or "bad_calibration"]


def _analyze_file(path: Path) -> dict[str, Any]:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    primary_counts: collections.Counter[str] = collections.Counter()
    tag_counts: collections.Counter[str] = collections.Counter()
    missed_cwes: collections.Counter[str] = collections.Counter()
    verdict_counts: collections.Counter[str] = collections.Counter()
    confidence_histogram: collections.Counter[str] = collections.Counter()

    for row in rows:
        primary, tags = categorize_error_record(row)
        primary_counts[primary] += 1
        for tag in tags:
            tag_counts[tag] += 1
        pred = row.get("prediction") or {}
        if pred.get("vulnerable"):
            for cwe in pred.get("cwe_ids") or []:
                missed_cwes[str(cwe)] += 1
        for verdict, conf in _extract_verdicts_and_confidences(row):
            verdict_counts[verdict] += 1
            confidence_histogram[str(conf)] += 1

    return {
        "path": str(path),
        "total_errors": len(rows),
        "primary_counts": dict(primary_counts),
        "tag_counts": dict(tag_counts),
        "missed_cwe_counts": dict(missed_cwes.most_common()),
        "verifier_verdict_counts": dict(verdict_counts),
        "confidence_clusters": dict(confidence_histogram.most_common(15)),
    }


def mine_errors(
    baseline_path: Path = DEFAULT_BASELINE_ERRORS,
    single_agent_path: Path | None = DEFAULT_SINGLE_ERRORS,
    out_path: Path | None = DEFAULT_SUMMARY_OUT,
) -> dict[str, Any]:
    """Summarize aggregate failure patterns across Brick 2 errors without exporting test rows."""
    if not baseline_path.exists():
        raise FileNotFoundError(f"Missing baseline error file: {baseline_path}")

    baseline_summary = _analyze_file(baseline_path)
    single_summary = (
        _analyze_file(single_agent_path)
        if single_agent_path is not None and single_agent_path.exists()
        else None
    )

    combined_cwes: collections.Counter[str] = collections.Counter(baseline_summary["missed_cwe_counts"])
    if single_summary:
        combined_cwes.update(single_summary["missed_cwe_counts"])
    max_weight = max(combined_cwes.values(), default=1)
    cwe_weights = {
        cwe: round(1.0 + 2.0 * (count / max_weight), 3)
        for cwe, count in combined_cwes.most_common()
    }

    summary = {
        "baseline": baseline_summary,
        "single_agent": single_summary,
        "cwe_priority_weights": cwe_weights,
        "recommended_curations": {
            "over_flagged_safe_target": "Include 40% clean / patched diffs across Finder splits, retaining noisy SAST alerts cleanly.",
            "sycophantic_verifier_target": "Train verifier-lora on 45% refuted pairs from paired patches and clean PRs (confidence 5-20).",
            "bad_calibration_target": "Include noisy-but-real positive candidates mapped to confirmed (86-96) instead of uncertain (70-79).",
            "wrong_cwe_target": "Prioritize CWE-enriched multi-language CVE pairs covering top confused CWEs.",
        },
    }

    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE_ERRORS)
    parser.add_argument("--single-agent", type=Path, default=DEFAULT_SINGLE_ERRORS)
    parser.add_argument("--out", type=Path, default=DEFAULT_SUMMARY_OUT)
    args = parser.parse_args()
    summary = mine_errors(args.baseline, args.single_agent, args.out)
    print(json.dumps(
        {
            "baseline_tags": summary["baseline"]["tag_counts"],
            "single_tags": (summary["single_agent"] or {}).get("tag_counts"),
            "top_cwe_weights": list(summary["cwe_priority_weights"].items())[:10],
            "out": str(args.out),
        },
        indent=2,
    ))


if __name__ == "__main__":
    main()
