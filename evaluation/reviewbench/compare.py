"""Compare reports only when their dataset, case roster, repeats and threshold agree."""

import json
from pathlib import Path
from typing import Any

from evaluation.reviewbench.io import write_json


def compare(paths: list[Path], output: Path) -> dict[str, Any]:
    if len(paths) < 2:
        raise ValueError("Comparison requires at least two reports")
    reports = [json.loads(p.read_text()) for p in paths]

    def identity(report: dict[str, Any]) -> tuple[Any, ...]:
        return (
            report["provenance"]["dataset_lock_sha256"],
            report["scorer_sha256"],
            report["experiment"]["split"],
            report["experiment"]["threshold"],
            sorted((r["case_id"], r["repeat"]) for r in report["case_counts"]),
        )

    if any(identity(r) != identity(reports[0]) for r in reports[1:]):
        raise ValueError(
            "Reports differ in dataset, scoring code, split, threshold, or case roster"
        )
    result = {
        "comparisons": [
            {
                "report": str(path),
                "experiment": report["experiment"],
                "metrics": report["metrics"],
                "operational": report["operational"],
                "uncertainty": report["uncertainty"],
            }
            for path, report in zip(paths, reports, strict=True)
        ],
        "interpretation": "Descriptive comparison; overlapping intervals do not test a paired difference.",
    }
    write_json(output, result)
    return result
