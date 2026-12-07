"""Brick 4 Step 2 tests: adapter weights, training loss curves, and unconstrained JSON validity."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ml.trainer_common import (
    BASE_MODEL_ID,
    MAX_ADAPTER_BYTES,
    TARGET_MODULES,
    summarize_loss_history,
)

ADAPTER_DIR = Path("ml/artifacts/adapters")
METRICS_DIR = Path("ml/artifacts")


def test_loss_summary_helper_detects_nans_and_converging_curves() -> None:
    good_log = [
        {"step": 5, "loss": 1.2, "epoch": 0.25},
        {"step": 10, "loss": 1.0, "epoch": 0.5},
        {"step": 15, "loss": 0.85, "epoch": 0.75},
        {"step": 20, "loss": 0.65, "epoch": 1.0},
        {"step": 25, "loss": 0.55, "epoch": 1.25},
        {"step": 30, "loss": 0.45, "epoch": 1.5},
        {"step": 20, "eval_loss": 0.72},
        {"step": 30, "eval_loss": 0.58},
    ]
    good = summarize_loss_history(good_log)
    assert good["has_nan"] is False
    assert good["loss_monotonically_decreasing"] is True

    bad_nan = summarize_loss_history([{"step": 5, "loss": float("nan"), "epoch": 0.2}])
    assert bad_nan["has_nan"] is True
    assert bad_nan["loss_monotonically_decreasing"] is False


@pytest.mark.parametrize(
    ("adapter_name", "metrics_file"),
    [
        ("finder-lora", "finder_train_metrics.json"),
        ("verifier-lora", "verifier_train_metrics.json"),
    ],
)
def test_trained_adapter_artifacts_and_validation_json_gate(
    adapter_name: str, metrics_file: str
) -> None:
    adapter_path = ADAPTER_DIR / adapter_name
    metrics_path = METRICS_DIR / metrics_file
    if not adapter_path.is_dir() or not metrics_path.exists():
        pytest.fail(
            f"Missing trained adapter or metrics ({adapter_path}, {metrics_path}); "
            "run `modal run infra/modal/train_lora.py` first."
        )

    config_path = adapter_path / "adapter_config.json"
    weights_path = adapter_path / "adapter_model.safetensors"
    assert config_path.exists()
    assert weights_path.exists()

    total_bytes = sum(p.stat().st_size for p in adapter_path.rglob("*") if p.is_file())
    assert 0 < total_bytes < MAX_ADAPTER_BYTES

    cfg = json.loads(config_path.read_text(encoding="utf-8"))
    accepted_bases = {BASE_MODEL_ID, f"unsloth/{BASE_MODEL_ID.split('/', 1)[1]}"}
    assert cfg["base_model_name_or_path"] in accepted_bases
    assert cfg["r"] == 16
    assert cfg["lora_alpha"] == 16
    assert set(TARGET_MODULES).issubset(set(cfg["target_modules"]))

    metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
    assert metrics["adapter_name"] == adapter_name
    assert metrics["has_nan"] is False
    assert metrics["loss_monotonically_decreasing"] is True
    assert metrics["val_json_validity_pct"] >= 99.0
