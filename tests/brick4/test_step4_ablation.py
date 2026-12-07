"""Brick 4 Step 4 tests: frozen held-out LoRA re-eval improvements and ablation plots."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

BASELINE_PATH = Path("evaluation/results/baseline_metrics.json")
LORA_PATH = Path("evaluation/results/lora_metrics.json")
PLOTS_DIR = Path("evaluation/results/plots")
EXPECTED_PLOTS = (
    "ablation_single_vs_multi.png",
    "ablation_base_vs_lora_vs_teacher.png",
    "ablation_confidence_curve.png",
    "ablation_latency_cost.png",
)


def test_lora_ablation_beats_frozen_baseline_and_plots_exist() -> None:
    if not LORA_PATH.exists():
        pytest.fail(
            f"Missing LoRA metrics ({LORA_PATH}); run `evaluation.run_eval --model-profile lora_8b` first."
        )

    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    lora = json.loads(LORA_PATH.read_text(encoding="utf-8"))

    # Must evaluate exact frozen held-out split and metric formulas.
    assert lora["dataset_hash"] == baseline["dataset_hash"]
    assert lora["dataset_size"] == baseline["dataset_size"]
    assert 150 <= lora["dataset_size"] <= 200
    assert lora["metric_formula_hash"] == baseline["metric_formula_hash"]
    assert lora["model_profile"] == "lora_8b"

    # Regression gates over Brick 2 Base 8B multi-agent baseline.
    assert lora["f1"] > baseline["f1"]
    assert lora["fpr"] < baseline["fpr"]
    assert lora["verifier_specificity"] > baseline["verifier_specificity"]
    assert lora["json_validity_pct"] == 100.0

    for filename in EXPECTED_PLOTS:
        plot_path = PLOTS_DIR / filename
        assert plot_path.exists(), f"Missing ablation chart: {plot_path}"
        data = plot_path.read_bytes()
        assert len(data) > 4096
        assert data.startswith(b"\x89PNG\r\n\x1a\n")
