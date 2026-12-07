"""Train Stage 2 verifier-lora adapter using 16-bit BF16 Unsloth LoRA."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from ml.trainer_common import BASE_MODEL_ID, BASE_MODEL_REVISION, AdapterTrainConfig, train_adapter


def default_verifier_config(
    *,
    data_dir: Path = Path("ml/data"),
    output_dir: Path = Path("ml/artifacts/adapters/verifier-lora"),
    metrics_out: Path = Path("ml/artifacts/verifier_train_metrics.json"),
    work_dir: Path = Path("ml/outputs/verifier-lora"),
    load_in_4bit: bool = False,
    learning_rate: float = 5e-5,
    epochs: int = 2,
) -> AdapterTrainConfig:
    return AdapterTrainConfig(
        adapter_name="verifier-lora",
        task="verifier",
        train_file=data_dir / "verifier_train.jsonl",
        val_file=data_dir / "verifier_val.jsonl",
        output_dir=output_dir,
        metrics_out=metrics_out,
        work_dir=work_dir,
        base_model=BASE_MODEL_ID,
        model_revision=BASE_MODEL_REVISION,
        load_in_4bit=load_in_4bit,
        learning_rate=learning_rate,
        num_train_epochs=epochs,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("ml/data"))
    parser.add_argument("--output-dir", type=Path, default=Path("ml/artifacts/adapters/verifier-lora"))
    parser.add_argument("--metrics-out", type=Path, default=Path("ml/artifacts/verifier_train_metrics.json"))
    parser.add_argument("--work-dir", type=Path, default=Path("ml/outputs/verifier-lora"))
    parser.add_argument("--load-in-4bit", action="store_true")
    parser.add_argument("--lr", type=float, default=5e-5)
    parser.add_argument("--epochs", type=int, default=2)
    args = parser.parse_args()

    cfg = default_verifier_config(
        data_dir=args.data_dir,
        output_dir=args.output_dir,
        metrics_out=args.metrics_out,
        work_dir=args.work_dir,
        load_in_4bit=args.load_in_4bit,
        learning_rate=args.lr,
        epochs=args.epochs,
    )
    print(json.dumps(train_adapter(cfg), indent=2))


if __name__ == "__main__":
    main()
