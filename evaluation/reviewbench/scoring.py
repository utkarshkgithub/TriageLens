"""Human-adjudicated finding metrics with repository-clustered bootstrap intervals."""

import json
import math
import random
from pathlib import Path
from typing import Any

from evaluation.reviewbench.dataset import load_dataset
from evaluation.reviewbench.io import digest, read_jsonl, write_json
from evaluation.reviewbench.models import Case, Experiment, Judgment, Outcome, Prediction


def emitted(outcome: Outcome, threshold: int) -> list[Prediction]:
    return [
        f
        for f in outcome.findings
        if f.score >= threshold and f.verdict != "refuted" and not f.pre_existing
    ]


def load_run(root: Path, dataset: Path) -> tuple[dict[str, Any], list[Outcome]]:
    run = json.loads((root / "run.json").read_text())
    if digest(dataset / "dataset.lock.json") != run["dataset_lock_sha256"]:
        raise ValueError("Run and scoring dataset differ")
    config = Experiment.model_validate(run["config"])
    cases = [Case.model_validate(c) for c in run["cases"]]
    expected = {(c.id, r) for c in cases for r in range(config.repeats)}
    rows = [
        Outcome.model_validate_json(p.read_text())
        for p in sorted((root / "outcomes").glob("*.json"))
    ]
    actual = [(r.case_id, r.repeat) for r in rows]
    if len(actual) != len(set(actual)) or set(actual) != expected:
        raise ValueError("Missing, extra, or duplicate case outcomes; run is not complete")
    if not (root / "finished.json").exists():
        raise ValueError("Experiment has not finished")
    return run, rows


def queue(run_root: Path, dataset: Path, destination: Path) -> None:
    run, rows = load_run(run_root, dataset)
    _, refs = load_dataset(dataset)
    threshold = run["config"]["threshold"]
    records = []
    template = []
    for row in rows:
        for finding in row.findings:
            records.append(
                {
                    "case_id": row.case_id,
                    "repeat": row.repeat,
                    "prediction_id": finding.id,
                    # Hide model names and confidence from the adjudication display.
                    "finding": {
                        "file": finding.file,
                        "line_start": finding.line_start,
                        "line_end": finding.line_end,
                        "message": finding.message,
                    },
                    "references": [
                        r.model_dump(mode="json") for r in refs if r.case_id == row.case_id
                    ],
                }
            )
            template.append(
                {
                    "case_id": row.case_id,
                    "repeat": row.repeat,
                    "prediction_id": finding.id,
                    "label": None,
                    "reference_id": None,
                    "rationale": "",
                    "adjudicator": "",
                }
            )
    destination.mkdir(parents=True, exist_ok=False)
    write_json(destination / "queue.json", records)
    with (destination / "judgments.template.jsonl").open("x") as stream:
        for item in template:
            stream.write(json.dumps(item) + "\n")
    write_json(
        destination / "queue.lock.json",
        {
            "run_sha256": digest(run_root / "run.json"),
            "outcomes": {p.name: digest(p) for p in sorted((run_root / "outcomes").glob("*.json"))},
            "threshold": threshold,
        },
    )


def divide(a: int, b: int) -> float | None:
    return a / b if b else None


def summarize(counts: list[dict[str, Any]]) -> dict[str, Any]:
    totals = {
        k: sum(c[k] for c in counts)
        for k in (
            "matched",
            "references",
            "emitted",
            "false_positive",
            "duplicates",
            "valid_unlisted",
            "out_of_scope",
            "complete",
            "cases",
            "clean_cases",
            "clean_false_comments",
        )
    }
    tp, predicted, gold = totals["matched"], totals["emitted"], totals["references"]
    return {
        **totals,
        "reference_precision": divide(tp, predicted),
        "reference_recall": divide(tp, gold),
        "reference_f1": 2 * tp / (predicted + gold) if predicted + gold else None,
        "adjudicated_precision": divide(tp + totals["valid_unlisted"], predicted),
        "duplicate_rate": divide(totals["duplicates"], predicted),
        "completion_rate": divide(totals["complete"], totals["cases"]),
        "false_comments_per_reviewed_clean_pr": divide(
            totals["clean_false_comments"], totals["clean_cases"]
        ),
    }


def bootstrap(counts: list[dict[str, Any]], iterations: int = 1000) -> dict[str, Any]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in counts:
        groups.setdefault(row["repository"], []).append(row)
    keys = sorted(groups)
    if len(keys) < 2:
        return {"available": False, "reason": "At least two repository clusters are required"}
    rng = random.Random(20261206)
    values: dict[str, list[float]] = {
        k: [] for k in ("reference_precision", "reference_recall", "adjudicated_precision")
    }
    for _ in range(iterations):
        sample = [row for key in rng.choices(keys, k=len(keys)) for row in groups[key]]
        result = summarize(sample)
        for key in values:
            if result[key] is not None:
                values[key].append(result[key])
    return {
        "available": True,
        "method": "repository-cluster percentile bootstrap",
        "iterations": iterations,
        "seed": 20261206,
        "intervals_95": {
            k: [sorted(v)[int(0.025 * (len(v) - 1))], sorted(v)[int(0.975 * (len(v) - 1))]]
            if v
            else None
            for k, v in values.items()
        },
    }


def score(run_root: Path, dataset: Path, adjudication: Path, destination: Path) -> dict[str, Any]:
    run, rows = load_run(run_root, dataset)
    cases, references = load_dataset(dataset)
    case_by_id = {c.id: c for c in cases}
    refs = {r.id: r for r in references}
    config = Experiment.model_validate(run["config"])
    lock = json.loads((adjudication / "queue.lock.json").read_text())
    hashes = {p.name: digest(p) for p in sorted((run_root / "outcomes").glob("*.json"))}
    if lock != {
        "run_sha256": digest(run_root / "run.json"),
        "outcomes": hashes,
        "threshold": config.threshold,
    }:
        raise ValueError("Run changed since adjudication queue was created")
    judgments = read_jsonl(adjudication / "judgments.jsonl", Judgment)
    by_prediction = {(j.case_id, j.repeat, j.prediction_id): j for j in judgments}
    expected = {(r.case_id, r.repeat, f.id) for r in rows for f in r.findings}
    if len(by_prediction) != len(judgments) or set(by_prediction) != expected:
        raise ValueError(
            "Every retained finding requires exactly one judgment; extras are forbidden"
        )
    primary: set[tuple[str, int]] = set()
    for judgment in judgments:
        if judgment.reference_id is not None:
            if (
                judgment.reference_id not in refs
                or refs[judgment.reference_id].case_id != judgment.case_id
            ):
                raise ValueError("Judgment refers to another case or a nonexistent reference")
            if judgment.label == "match":
                identity = (judgment.reference_id, judgment.repeat)
                if identity in primary:
                    raise ValueError("A reference cannot earn credit twice in one repeat")
                primary.add(identity)
    for judgment in judgments:
        if (
            judgment.label == "duplicate"
            and (judgment.reference_id, judgment.repeat) not in primary
        ):
            raise ValueError("Duplicate requires a primary match in the same review")
    counts: list[dict[str, Any]] = []
    matched_refs: set[tuple[str, int]] = set()
    for row in rows:
        case = case_by_id[row.case_id]
        gold = [r for r in references if r.case_id == case.id]
        tally = {
            "matched": 0,
            "false_positive": 0,
            "duplicates": 0,
            "valid_unlisted": 0,
            "out_of_scope": 0,
        }
        local = [
            by_prediction[(row.case_id, row.repeat, f.id)] for f in emitted(row, config.threshold)
        ]
        for j in local:
            if j.reference_id is not None:
                identity = (j.reference_id, row.repeat)
                tally["duplicates" if identity in matched_refs else "matched"] += 1
                matched_refs.add(identity)
            else:
                tally[j.label] += 1
        counts.append(
            {
                **tally,
                "case_id": case.id,
                "repeat": row.repeat,
                "repository": case.repository,
                "references": len(gold),
                "emitted": len(local),
                "complete": int(row.status == "complete"),
                "cases": 1,
                "clean_cases": int(case.reviewed_clean),
                "clean_false_comments": (tally["false_positive"] + tally["out_of_scope"])
                if case.reviewed_clean
                else 0,
            }
        )
    latencies = sorted(r.latency_ms for r in rows)
    strata: dict[str, Any] = {}
    for field in ("severity", "category", "context_required"):
        strata[field] = {}
        for value in sorted({getattr(r, field) for r in references}):
            targets = [
                r
                for r in references
                if getattr(r, field) == value and r.case_id in {row.case_id for row in rows}
            ]
            denominator = len(targets) * config.repeats
            numerator = sum(
                (r.id, n) in matched_refs for r in targets for n in range(config.repeats)
            )
            strata[field][value] = {
                "detected": numerator,
                "references": denominator,
                "recall": divide(numerator, denominator),
            }
    report = {
        "schema_version": 1,
        "experiment": config.model_dump(mode="json"),
        "metrics": summarize(counts),
        "per_repeat": {
            str(n): summarize([c for c in counts if c["repeat"] == n])
            for n in range(config.repeats)
        },
        "uncertainty": bootstrap(counts),
        "reference_recall_by": strata,
        "operational": {
            "p50_latency_ms": latencies[math.ceil(0.5 * len(rows)) - 1],
            "p95_latency_ms": latencies[math.ceil(0.95 * len(rows)) - 1],
            "prompt_tokens": sum(r.prompt_tokens or 0 for r in rows)
            if all(r.prompt_tokens is not None for r in rows)
            else None,
            "completion_tokens": sum(r.completion_tokens or 0 for r in rows)
            if all(r.completion_tokens is not None for r in rows)
            else None,
            "attempted_calls": sum(r.attempted_calls for r in rows),
            "schema_valid_calls": sum(r.valid_calls for r in rows),
            "errors": sum(r.status == "error" for r in rows),
            "incomplete": sum(r.status == "incomplete" for r in rows),
        },
        "provenance": {
            "run_sha256": digest(run_root / "run.json"),
            "judgments_sha256": digest(adjudication / "judgments.jsonl"),
            "dataset_lock_sha256": run["dataset_lock_sha256"],
        },
        "limitations": [
            "Reference labels are upstream judgments and are not exhaustive ground truth.",
            "Reference precision counts valid unlisted findings separately; adjudicated precision includes them.",
            "Errors and incomplete reviews remain in recall and completion denominators.",
            "No reviewed-clean controls exist in this imported corpus; clean-PR noise is unavailable.",
            "Changed-head-file context only; no whole-repository retrieval or execution validation.",
            "Public benchmark contamination cannot be excluded; this is not an official leaderboard score.",
            "Model revision is operator-declared; tokens exclude infrastructure and monetary costs.",
        ],
        "case_counts": counts,
    }
    if config.split != "test":
        curve = {}
        for threshold in (0, 40, 60, 80, 90, 100):
            detected: set[tuple[str, int]] = set()
            total = valid_unlisted = 0
            for row in rows:
                for finding in emitted(row, threshold):
                    total += 1
                    judgment = by_prediction[(row.case_id, row.repeat, finding.id)]
                    if judgment.reference_id is not None:
                        detected.add((judgment.reference_id, row.repeat))
                    valid_unlisted += judgment.label == "valid_unlisted"
            curve[str(threshold)] = {
                "emitted": total,
                "matched": len(detected),
                "reference_precision": divide(len(detected), total),
                "adjudicated_precision": divide(len(detected) + valid_unlisted, total),
                "reference_recall": divide(len(detected), sum(c["references"] for c in counts)),
            }
        report["threshold_curve"] = curve
    report["scorer_sha256"] = digest(Path(__file__))
    write_json(destination, report)
    return report
