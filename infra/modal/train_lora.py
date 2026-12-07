"""Modal serverless L40S/A100 training runner for 16-bit BF16 finder-lora & verifier-lora."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import modal

GPU_TYPE = os.environ.get("TRIAGELENS_TRAIN_GPU", "L40S")

app = modal.App("triagelens-train-lora")

train_image = (
    modal.Image.debian_slim(python_version="3.12")
    .apt_install("git", "build-essential")
    .uv_pip_install("torch>=2.5.1", "packaging", "ninja")
    .uv_pip_install(
        "unsloth",
        "transformers",
        "trl",
        "peft",
        "accelerate",
        "datasets",
        "bitsandbytes",
        "pydantic>=2.10",
        "pydantic-settings",
        "hf-transfer",
    )
    .add_local_dir(
        "ml",
        remote_path="/workspace/ml",
        ignore=["cache", "outputs", "artifacts", "__pycache__", "*.pyc"],
    )
    .add_local_dir(
        "backend/app",
        remote_path="/workspace/backend/app",
        ignore=["__pycache__", "*.pyc"],
    )
)

hf_cache = modal.Volume.from_name("triagelens-hf-cache", create_if_missing=True)
lora_weights = modal.Volume.from_name("triagelens-lora-weights", create_if_missing=True)


def _download_volume_tree(volume: modal.Volume, remote_dir: str, local_dir: Path) -> None:
    local_dir.mkdir(parents=True, exist_ok=True)
    for entry in volume.listdir(remote_dir, recursive=True):
        if entry.type == modal.volume.FileEntryType.DIRECTORY:
            continue
        rel = entry.path.removeprefix(remote_dir.lstrip("/") + "/").lstrip("/")
        dest = local_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("wb") as handle:
            for chunk in volume.read_file(entry.path):
                handle.write(chunk)


@app.function(
    image=train_image,
    gpu=GPU_TYPE,
    timeout=3600,
    env={
        "PYTHONPATH": "/workspace:/workspace/backend",
        "HF_HOME": "/root/.cache/huggingface",
        "HF_HUB_ENABLE_HF_TRANSFER": "1",
        "TOKENIZERS_PARALLELISM": "false",
    },
    volumes={
        "/root/.cache/huggingface": hf_cache,
        "/weights": lora_weights,
    },
)
def train_both_remote(
    *,
    load_in_4bit: bool = False,
    lr: float = 5e-5,
    epochs: int = 2,
    which: str = "both",
    finder_loss_stats: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from ml.train_finder import default_finder_config
    from ml.train_verifier import default_verifier_config
    from ml.trainer_common import evaluate_saved_adapter, train_adapter

    data_dir = Path("/workspace/ml/data")
    results: dict[str, Any] = {}
    lora_weights.reload()

    if which in ("both", "finder"):
        finder_cfg = default_finder_config(
            data_dir=data_dir,
            output_dir=Path("/weights/finder-lora"),
            metrics_out=Path("/weights/finder_train_metrics.json"),
            work_dir=Path("/tmp/work/finder-lora"),
            load_in_4bit=load_in_4bit,
            learning_rate=lr,
            epochs=epochs,
        )
        results["finder"] = train_adapter(finder_cfg)
        hf_cache.commit()
        lora_weights.commit()
    elif which in ("finalize_finder", "finalize_and_verifier"):
        eval_res = evaluate_saved_adapter(
            Path("/weights/finder-lora"),
            data_dir / "finder_val.jsonl",
            task="finder",
        )
        train_lines = sum(1 for ln in (data_dir / "finder_train.jsonl").read_text().splitlines() if ln.strip())
        finder_summary = {
            "adapter_name": "finder-lora",
            "task": "finder",
            "base_model": "Qwen/Qwen2.5-Coder-7B-Instruct",
            "model_revision": "c03e6d358207e414f1eca0bb1891e29f1db0e242",
            "load_in_4bit": load_in_4bit,
            "r": 16,
            "lora_alpha": 16,
            "learning_rate": lr,
            "train_examples": train_lines,
            **eval_res,
            **(finder_loss_stats or {}),
        }
        Path("/weights/finder_train_metrics.json").write_text(
            json.dumps(finder_summary, indent=2) + "\n", encoding="utf-8"
        )
        results["finder"] = finder_summary
        lora_weights.commit()

    if which in ("both", "verifier", "finalize_and_verifier"):
        verifier_cfg = default_verifier_config(
            data_dir=data_dir,
            output_dir=Path("/weights/verifier-lora"),
            metrics_out=Path("/weights/verifier_train_metrics.json"),
            work_dir=Path("/tmp/work/verifier-lora"),
            load_in_4bit=load_in_4bit,
            learning_rate=lr,
            epochs=epochs,
        )
        results["verifier"] = train_adapter(verifier_cfg)
        hf_cache.commit()
        lora_weights.commit()

    return results


@app.local_entrypoint()
def main(
    load_in_4bit: bool = False,
    lr: float = 5e-5,
    epochs: int = 2,
    which: str = "both",
    finder_loss_file: str = "",
) -> None:
    finder_loss_stats = None
    if finder_loss_file and Path(finder_loss_file).exists():
        finder_loss_stats = json.loads(Path(finder_loss_file).read_text(encoding="utf-8"))
    summary = train_both_remote.remote(
        load_in_4bit=load_in_4bit,
        lr=lr,
        epochs=epochs,
        which=which,
        finder_loss_stats=finder_loss_stats,
    )
    artifacts = Path("ml/artifacts")
    artifacts.mkdir(parents=True, exist_ok=True)
    if which in ("both", "finder", "finalize_finder", "finalize_and_verifier"):
        _download_volume_tree(lora_weights, "/finder-lora", artifacts / "adapters" / "finder-lora")
        if "finder" in summary:
            (artifacts / "finder_train_metrics.json").write_text(
                json.dumps(summary["finder"], indent=2) + "\n", encoding="utf-8"
            )
    if which in ("both", "verifier", "finalize_and_verifier"):
        _download_volume_tree(lora_weights, "/verifier-lora", artifacts / "adapters" / "verifier-lora")
        if "verifier" in summary:
            (artifacts / "verifier_train_metrics.json").write_text(
                json.dumps(summary["verifier"], indent=2) + "\n", encoding="utf-8"
            )
    print(json.dumps(
        {
            name: {
                "adapter_mb": info["adapter_mb"],
                "val_json_validity_pct": info["val_json_validity_pct"],
                "has_nan": info["has_nan"],
                "loss_monotonically_decreasing": info["loss_monotonically_decreasing"],
                "start_window_loss": info["start_window_loss"],
                "end_window_loss": info["end_window_loss"],
            }
            for name, info in summary.items()
        },
        indent=2,
    ))
