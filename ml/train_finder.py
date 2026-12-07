"""Train Stage 1 finder-lora adapter using 16-bit BF16 Unsloth LoRA."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from ml.trainer_common import BASE_MODEL_ID, BASE_MODEL_REVISION, AdapterTrainConfig, train_adapter


def default_finder_config(
    *,
    data_dir: Path = Path("ml/data"),
    output_dir: Path = Path("ml/artifacts/adapters/finder-lora"),
    metrics_out: Path = Path("ml/artifacts/finder_train_metrics.json"),
    work_dir: Path = Path("ml/outputs/finder-lora"),
    load_in_4bit: bool = False,
    learning_rate: float = 1e-4,
    epochs: int = 3,
) -> AdapterTrainConfig:
    return AdapterTrainConfig(
        adapter_name="finder-lora",
        task="finder",
        train_file=data_dir / "finder_train.jsonl",
        val_file=data_dir / "finder_val.jsonl",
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
    parser.add_argument("--output-dir", type=Path, default=Path("ml/artifacts/adapters/finder-lora"))
    parser.add_argument("--metrics-out", type=Path, default=Path("ml/artifacts/finder_train_metrics.json"))
    parser.add_argument("--work-dir", type=Path, default=Path("ml/outputs/finder-lora"))
    parser.add_argument("--load-in-4bit", action="store_true")
    parser.add_argument("--lr", type=float, default=1e-4)
    parser.add_argument("--epochs", type=int, default=3)
    args = parser.parse_args()

    cfg = default_finder_config(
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
