"""Select a publication threshold on calibration data, never on final-test results."""

import json
from pathlib import Path
from typing import Any

from evaluation.reviewbench.io import digest, write_json


def calibrate(
    report_path: Path, output: Path, minimum_precision: float, minimum_findings: int = 20
) -> dict[str, Any]:
    if not 0 < minimum_precision <= 1 or minimum_findings < 1:
        raise ValueError("Precision must be in (0, 1] and minimum findings must be positive")
    report = json.loads(report_path.read_text())
    if report["experiment"]["split"] != "calibration":
        raise ValueError("Threshold selection requires the calibration split")
    if report["metrics"]["completion_rate"] != 1:
        raise ValueError("Fix incomplete reviews before selecting a threshold")
    eligible = [
        (int(t), row)
        for t, row in report["threshold_curve"].items()
        if row["emitted"] >= minimum_findings
        and row["adjudicated_precision"] is not None
        and row["adjudicated_precision"] >= minimum_precision
    ]
    if not eligible:
        raise ValueError("No threshold meets the requested precision and sample-size criteria")
    threshold, row = max(
        eligible,
        key=lambda pair: (
            pair[1]["reference_recall"] or 0,
            pair[1]["adjudicated_precision"],
            pair[0],
        ),
    )
    result = {
        "threshold": threshold,
        "calibration_metrics": row,
        "minimum_precision": minimum_precision,
        "minimum_findings": minimum_findings,
        "report_sha256": digest(report_path),
        "caution": "Selection uses observed precision, not a statistical guarantee. Validate on untouched test data.",
    }
    write_json(output, result)
    return result
