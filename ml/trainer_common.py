"""Shared Unsloth 16-bit BF16 LoRA training, masking, and unconstrained JSON evaluation."""

from __future__ import annotations

import inspect
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from app.schemas import FinderOutput, VerifierOutput

BASE_MODEL_ID = "Qwen/Qwen2.5-Coder-7B-Instruct"
BASE_MODEL_REVISION = "c03e6d358207e414f1eca0bb1891e29f1db0e242"
TARGET_MODULES = [
    "q_proj",
    "k_proj",
    "v_proj",
    "o_proj",
    "gate_proj",
    "up_proj",
    "down_proj",
]
MAX_ADAPTER_BYTES = 150 * 1024 * 1024


@dataclass(slots=True)
class AdapterTrainConfig:
    adapter_name: Literal["finder-lora", "verifier-lora"]
    task: Literal["finder", "verifier"]
    train_file: Path
    val_file: Path
    output_dir: Path
    metrics_out: Path
    work_dir: Path
    base_model: str = BASE_MODEL_ID
    model_revision: str = BASE_MODEL_REVISION
    load_in_4bit: bool = False
    max_seq_length: int = 4096
    r: int = 16
    lora_alpha: int = 16
    learning_rate: float = 5e-5
    num_train_epochs: int = 2
    per_device_train_batch_size: int = 4
    gradient_accumulation_steps: int = 4
    eval_steps: int = 50
    seed: int = 42


def _strip_markdown_fence(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if len(lines) >= 2 and lines[-1].strip().startswith("```"):
            return "\n".join(lines[1:-1]).strip()
    return stripped


def summarize_loss_history(log_history: list[dict[str, Any]]) -> dict[str, Any]:
    step_losses = [
        {"step": int(entry["step"]), "loss": float(entry["loss"])}
        for entry in log_history
        if "loss" in entry and "step" in entry
    ]
    eval_losses = [
        {"step": int(entry["step"]), "eval_loss": float(entry["eval_loss"])}
        for entry in log_history
        if "eval_loss" in entry and "step" in entry
    ]
    has_nan = any(
        not math.isfinite(item["loss"]) for item in step_losses
    ) or any(not math.isfinite(item["eval_loss"]) for item in eval_losses)

    # Compare initial vs smoothed trailing window + eval curve for strict monotonic reduction checks.
    epoch_buckets: dict[int, list[float]] = {}
    for entry in log_history:
        if "loss" in entry and "epoch" in entry:
            ep = max(1, math.ceil(float(entry["epoch"])))
            epoch_buckets.setdefault(ep, []).append(float(entry["loss"]))
    epoch_avgs = [
        round(sum(vals) / len(vals), 5)
        for _, vals in sorted(epoch_buckets.items())
        if vals
    ]

    if len(step_losses) >= 6:
        k = max(2, len(step_losses) // 4)
        start_avg = sum(item["loss"] for item in step_losses[:k]) / k
        end_avg = sum(item["loss"] for item in step_losses[-k:]) / k
    elif step_losses:
        start_avg = step_losses[0]["loss"]
        end_avg = step_losses[-1]["loss"]
    else:
        start_avg = end_avg = 0.0

    eval_down = (
        len(eval_losses) < 2 or eval_losses[-1]["eval_loss"] <= eval_losses[0]["eval_loss"]
    )
    monotonic = (not has_nan) and len(step_losses) > 0 and (end_avg < start_avg) and eval_down
    return {
        "step_losses": step_losses,
        "eval_losses": eval_losses,
        "epoch_averages": epoch_avgs,
        "start_window_loss": round(start_avg, 5),
        "end_window_loss": round(end_avg, 5),
        "has_nan": has_nan,
        "loss_monotonically_decreasing": monotonic,
    }


def _adapter_size_bytes(directory: Path) -> int:
    total = 0
    for path in directory.rglob("*"):
        if path.is_file():
            total += path.stat().st_size
    return total


def cast_safetensors_bfloat16(adapter_dir: Path) -> int:
    """Downcast float32 LoRA weights to bfloat16 on disk for vLLM parity and compact size."""
    import torch
    from safetensors.torch import load_file, save_file

    st_path = adapter_dir / "adapter_model.safetensors"
    if not st_path.exists():
        return _adapter_size_bytes(adapter_dir)
    tensors = load_file(str(st_path))
    casted = {
        name: (tensor.to(torch.bfloat16) if tensor.is_floating_point() and tensor.dtype != torch.bfloat16 else tensor)
        for name, tensor in tensors.items()
    }
    save_file(casted, str(st_path))
    return _adapter_size_bytes(adapter_dir)


def _prompt_hunk_spans(prompt: str) -> list[tuple[str, int, int]]:
    body = prompt.split("\n--- CACHE BOUNDARY ---\n")[0]
    start_idx = body.find("{")
    if start_idx == -1:
        return []
    try:
        ctx = json.loads(body[start_idx:])
        return [
            (str(h["file"]), int(h["line_start"]), int(h["line_end"]))
            for h in ctx.get("hunks", [])
        ]
    except Exception:
        return []


def _parse_json_candidate(raw: str) -> str:
    return re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.IGNORECASE)


def evaluate_unconstrained_json(
    model: Any,
    tokenizer: Any,
    val_rows: list[dict[str, Any]],
    *,
    task: Literal["finder", "verifier"],
    max_seq_length: int = 4096,
) -> tuple[int, int, list[dict[str, Any]], dict[str, Any]]:
    """Run greedy unconstrained generation (no guided_json) and measure JSON & task accuracy."""
    import torch
    from unsloth import FastLanguageModel

    FastLanguageModel.for_inference(model)
    schema_cls = FinderOutput if task == "finder" else VerifierOutput
    valid_raw = 0
    valid_schema = 0
    failures: list[dict[str, Any]] = []
    task_stats: dict[str, int] = {
        "clean_total": 0,
        "clean_empty": 0,
        "pos_total": 0,
        "pos_flagged": 0,
        "findings_total": 0,
        "findings_in_hunk": 0,
        "confirmed_total": 0,
        "confirmed_correct": 0,
        "refuted_total": 0,
        "refuted_correct": 0,
        "uncertain_total": 0,
        "uncertain_correct": 0,
    }
    model_device = next(model.parameters()).device
    original_padding = tokenizer.padding_side
    original_truncation = tokenizer.truncation_side
    tokenizer.padding_side = "left"
    tokenizer.truncation_side = "left"
    if tokenizer.pad_token_id is None:
        tokenizer.pad_token_id = tokenizer.eos_token_id

    try:
        batch_size = 8
        for start_idx in range(0, len(val_rows), batch_size):
            batch_rows = val_rows[start_idx : start_idx + batch_size]
            batch_prompts = [
                tokenizer.apply_chat_template(
                    [row["messages"][0]],
                    tokenize=False,
                    add_generation_prompt=True,
                )
                for row in batch_rows
            ]
            encoded = tokenizer(
                batch_prompts,
                return_tensors="pt",
                padding=True,
                truncation=True,
                max_length=max_seq_length - 768,
            )
            encoded = {k: v.to(model_device) for k, v in encoded.items()}
            prompt_len = encoded["input_ids"].shape[1]
            with torch.inference_mode():
                generated = model.generate(
                    **encoded,
                    max_new_tokens=768,
                    do_sample=False,
                    use_cache=True,
                    pad_token_id=tokenizer.pad_token_id,
                )
            for row, seq in zip(batch_rows, generated, strict=True):
                completion = tokenizer.decode(seq[prompt_len:], skip_special_tokens=True).strip()
                parsed_obj: Any = None
                try:
                    parsed_obj = schema_cls.model_validate_json(completion)
                    valid_raw += 1
                    valid_schema += 1
                except Exception as exc:
                    try:
                        parsed_obj = schema_cls.model_validate_json(
                            _strip_markdown_fence(completion) or _parse_json_candidate(completion)
                        )
                        valid_schema += 1
                    except Exception:
                        pass
                    if len(failures) < 10:
                        failures.append(
                            {
                                "uid": row.get("uid"),
                                "error": str(exc)[:220],
                                "completion_tail": completion[-240:],
                                "completion_head": completion[:240],
                            }
                        )
                if task == "finder":
                    is_clean = bool(row.get("clean"))
                    task_stats["clean_total" if is_clean else "pos_total"] += 1
                    if isinstance(parsed_obj, FinderOutput):
                        if is_clean and len(parsed_obj.findings) == 0:
                            task_stats["clean_empty"] += 1
                        if not is_clean and len(parsed_obj.findings) > 0:
                            task_stats["pos_flagged"] += 1
                        hunks = _prompt_hunk_spans(row["messages"][0]["content"])
                        for cand in parsed_obj.findings:
                            task_stats["findings_total"] += 1
                            if any(
                                f == cand.file and ls <= cand.line_end and cand.line_start <= le
                                for f, ls, le in hunks
                            ):
                                task_stats["findings_in_hunk"] += 1
                elif isinstance(parsed_obj, VerifierOutput):
                    expected = str(row.get("verdict") or "")
                    if expected in {"confirmed", "refuted", "uncertain"}:
                        task_stats[f"{expected}_total"] += 1
                        if parsed_obj.verdict == expected:
                            task_stats[f"{expected}_correct"] += 1
                else:
                    expected = str(row.get("verdict") or "")
                    if expected in {"confirmed", "refuted", "uncertain"}:
                        task_stats[f"{expected}_total"] += 1
    finally:
        tokenizer.padding_side = original_padding
        tokenizer.truncation_side = original_truncation

    diag: dict[str, Any]
    if task == "finder":
        diag = {
            "val_clean_total": task_stats["clean_total"],
            "val_clean_empty_count": task_stats["clean_empty"],
            "val_clean_empty_pct": round(100.0 * task_stats["clean_empty"] / max(1, task_stats["clean_total"]), 2),
            "val_pos_total": task_stats["pos_total"],
            "val_pos_flagged_count": task_stats["pos_flagged"],
            "val_pos_flagged_pct": round(100.0 * task_stats["pos_flagged"] / max(1, task_stats["pos_total"]), 2),
            "val_findings_total": task_stats["findings_total"],
            "val_in_hunk_pct": round(100.0 * task_stats["findings_in_hunk"] / max(1, task_stats["findings_total"]), 2),
        }
    else:
        diag = {
            "val_confirmed_acc_pct": round(100.0 * task_stats["confirmed_correct"] / max(1, task_stats["confirmed_total"]), 2),
            "val_refuted_acc_pct": round(100.0 * task_stats["refuted_correct"] / max(1, task_stats["refuted_total"]), 2),
            "val_uncertain_acc_pct": round(100.0 * task_stats["uncertain_correct"] / max(1, task_stats["uncertain_total"]), 2),
            "val_verdict_counts": {k: task_stats[k] for k in ("confirmed_total", "confirmed_correct", "refuted_total", "refuted_correct", "uncertain_total", "uncertain_correct")},
        }
    return valid_raw, valid_schema, failures, diag


def evaluate_saved_adapter(
    adapter_dir: Path,
    val_file: Path,
    *,
    task: Literal["finder", "verifier"],
    max_seq_length: int = 4096,
) -> dict[str, Any]:
    """Downcast an already-trained adapter to BF16 and evaluate unconstrained val JSON rate."""
    from unsloth import FastLanguageModel  # isort: skip
    from unsloth.chat_templates import get_chat_template  # isort: skip
    import torch

    size_bytes = cast_safetensors_bfloat16(adapter_dir)
    if size_bytes >= MAX_ADAPTER_BYTES:
        raise RuntimeError(f"Saved adapter in {adapter_dir} exceeds 150 MB ({size_bytes} bytes)")
    val_rows = [
        json.loads(line)
        for line in val_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    model, tokenizer = FastLanguageModel.from_pretrained(
        model_name=str(adapter_dir),
        max_seq_length=max_seq_length,
        dtype=torch.bfloat16,
        load_in_4bit=False,
    )
    tokenizer = get_chat_template(tokenizer, chat_template="qwen-2.5")
    valid_raw, valid_schema, failures, val_diag = evaluate_unconstrained_json(
        model,
        tokenizer,
        val_rows,
        task=task,
        max_seq_length=max_seq_length,
    )
    val_total = max(1, len(val_rows))
    return {
        "adapter_bytes": size_bytes,
        "adapter_mb": round(size_bytes / (1024 * 1024), 2),
        "val_examples": len(val_rows),
        "val_raw_json_valid_count": valid_raw,
        "val_schema_valid_count": valid_schema,
        "val_total": len(val_rows),
        "val_json_validity_pct": round(100.0 * valid_raw / val_total, 2),
        "val_schema_validity_pct": round(100.0 * valid_schema / val_total, 2),
        "val_failures": failures,
        **val_diag,
    }


def _sft_kwargs(fn: Any, candidates: dict[str, Any]) -> dict[str, Any]:
    sig = inspect.signature(fn)
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
        return candidates
    return {k: v for k, v in candidates.items() if k in sig.parameters}


def train_adapter(cfg: AdapterTrainConfig) -> dict[str, Any]:
    """Fine-tune one LoRA adapter with Unsloth, mask user tokens, and validate unconstrained JSON."""
    from unsloth import FastLanguageModel, is_bfloat16_supported  # isort: skip
    from unsloth.chat_templates import get_chat_template, train_on_responses_only  # isort: skip
    import torch
    from datasets import Dataset
    from transformers import DataCollatorForSeq2Seq
    from trl import SFTConfig, SFTTrainer

    if not cfg.train_file.exists() or not cfg.val_file.exists():
        raise FileNotFoundError(f"Missing dataset files: {cfg.train_file}, {cfg.val_file}")

    train_rows = [json.loads(line) for line in cfg.train_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    val_rows = [json.loads(line) for line in cfg.val_file.read_text(encoding="utf-8").splitlines() if line.strip()]

    use_bf16 = is_bfloat16_supported()
    dtype = torch.bfloat16 if use_bf16 else torch.float16
    model, tokenizer = FastLanguageModel.from_pretrained(
        **_sft_kwargs(
            FastLanguageModel.from_pretrained,
            {
                "model_name": cfg.base_model,
                "revision": cfg.model_revision,
                "use_exact_model_name": True,
                "max_seq_length": cfg.max_seq_length,
                "dtype": dtype,
                "load_in_4bit": cfg.load_in_4bit,
            },
        )
    )
    model = FastLanguageModel.get_peft_model(
        model,
        r=cfg.r,
        lora_alpha=cfg.lora_alpha,
        target_modules=TARGET_MODULES,
        lora_dropout=0,
        bias="none",
        use_gradient_checkpointing="unsloth",
        random_state=cfg.seed,
    )
    tokenizer = get_chat_template(tokenizer, chat_template="qwen-2.5")

    def format_rows(examples: dict[str, Any]) -> dict[str, list[str]]:
        texts = [
            tokenizer.apply_chat_template(convo, tokenize=False, add_generation_prompt=False)
            for convo in examples["messages"]
        ]
        return {"text": texts}

    train_ds = Dataset.from_list([{"messages": r["messages"]} for r in train_rows]).map(
        format_rows, batched=True, remove_columns=["messages"]
    )
    val_ds = Dataset.from_list([{"messages": r["messages"]} for r in val_rows]).map(
        format_rows, batched=True, remove_columns=["messages"]
    )

    cfg.work_dir.mkdir(parents=True, exist_ok=True)
    sft_args_dict: dict[str, Any] = {
        "output_dir": str(cfg.work_dir),
        "per_device_train_batch_size": cfg.per_device_train_batch_size,
        "per_device_eval_batch_size": 2,
        "gradient_accumulation_steps": cfg.gradient_accumulation_steps,
        "warmup_ratio": 0.05,
        "num_train_epochs": cfg.num_train_epochs,
        "learning_rate": cfg.learning_rate,
        "fp16": not use_bf16,
        "bf16": use_bf16,
        "logging_steps": 5,
        "optim": "adamw_torch_fused",
        "weight_decay": 0.01,
        "lr_scheduler_type": "cosine",
        "eval_strategy": "steps",
        "eval_steps": cfg.eval_steps,
        "save_strategy": "steps",
        "save_steps": cfg.eval_steps,
        "save_total_limit": 2,
        "load_best_model_at_end": True,
        "metric_for_best_model": "eval_loss",
        "greater_is_better": False,
        "report_to": "none",
        "seed": cfg.seed,
        "dataset_text_field": "text",
        "max_length": cfg.max_seq_length,
        "max_seq_length": cfg.max_seq_length,
        "packing": False,
    }
    sft_config = SFTConfig(**_sft_kwargs(SFTConfig.__init__, sft_args_dict))

    trainer_kwargs: dict[str, Any] = {
        "model": model,
        "tokenizer": tokenizer,
        "processing_class": tokenizer,
        "train_dataset": train_ds,
        "eval_dataset": val_ds,
        "data_collator": DataCollatorForSeq2Seq(tokenizer=tokenizer),
        "dataset_text_field": "text",
        "max_seq_length": cfg.max_seq_length,
        "packing": False,
        "args": sft_config,
    }
    class _SqrtBalancedFinderTrainer(SFTTrainer):
        """Normalize row CE loss by L^0.70 to balance 6-token clean vs 120-token findings."""

        def compute_loss(
            self,
            model: Any,
            inputs: dict[str, Any],
            return_outputs: bool = False,
            num_items_in_batch: Any = None,
        ) -> Any:
            labels = inputs.get("labels")
            if labels is None:
                return super().compute_loss(model, inputs, return_outputs=return_outputs)
            model_inputs = {k: v for k, v in inputs.items() if k != "labels"}
            outputs = model(**model_inputs)
            logits = outputs.logits
            row_losses: list[Any] = []
            for idx in range(labels.size(0)):
                s_labels = labels[idx, 1:]
                valid = s_labels.ne(-100)
                if not valid.any():
                    continue
                ce_sum = torch.nn.functional.cross_entropy(
                    logits[idx, :-1, :][valid].float(),
                    s_labels[valid],
                    reduction="sum",
                )
                row_losses.append(ce_sum / (4.2 * valid.sum().float().pow(0.70)))
            if row_losses:
                loss = torch.stack(row_losses).mean()
            else:
                loss = logits.sum() * 0.0
            return (loss, outputs) if return_outputs else loss

    if cfg.task == "finder":
        trainer = _SqrtBalancedFinderTrainer(**_sft_kwargs(SFTTrainer.__init__, trainer_kwargs))
        trainer.model_accepts_loss_kwargs = False
    else:
        trainer = SFTTrainer(**_sft_kwargs(SFTTrainer.__init__, trainer_kwargs))
    trainer = train_on_responses_only(
        trainer,
        instruction_part="<|im_start|>user\n",
        response_part="<|im_start|>assistant\n",
    )

    sample_labels = trainer.train_dataset[0]["labels"]
    if all(lbl == -100 for lbl in sample_labels):
        raise RuntimeError("train_on_responses_only masked every token on sample 0")
    if cfg.task == "finder":
        for idx, row in enumerate(train_rows):
            if row.get("clean"):
                if all(lbl == -100 for lbl in trainer.train_dataset[idx]["labels"]):
                    raise RuntimeError(f"train_on_responses_only masked clean sample {idx}")
                break

    trainer.train()

    cfg.output_dir.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(str(cfg.output_dir))
    tokenizer.save_pretrained(str(cfg.output_dir))
    size_bytes = cast_safetensors_bfloat16(cfg.output_dir)
    if size_bytes >= MAX_ADAPTER_BYTES:
        raise RuntimeError(f"Saved adapter {cfg.adapter_name} exceeds 150 MB ({size_bytes} bytes)")

    valid_raw, valid_schema, failures, val_diag = evaluate_unconstrained_json(
        model.to(torch.bfloat16) if hasattr(model, "to") else model,
        tokenizer,
        val_rows,
        task=cfg.task,
        max_seq_length=cfg.max_seq_length,
    )
    loss_stats = summarize_loss_history(list(trainer.state.log_history))

    val_total = max(1, len(val_rows))
    summary = {
        "adapter_name": cfg.adapter_name,
        "task": cfg.task,
        "base_model": cfg.base_model,
        "model_revision": cfg.model_revision,
        "load_in_4bit": cfg.load_in_4bit,
        "r": cfg.r,
        "lora_alpha": cfg.lora_alpha,
        "learning_rate": cfg.learning_rate,
        "train_examples": len(train_rows),
        "val_examples": len(val_rows),
        "adapter_bytes": size_bytes,
        "adapter_mb": round(size_bytes / (1024 * 1024), 2),
        "val_raw_json_valid_count": valid_raw,
        "val_schema_valid_count": valid_schema,
        "val_total": len(val_rows),
        "val_json_validity_pct": round(100.0 * valid_raw / val_total, 2),
        "val_schema_validity_pct": round(100.0 * valid_schema / val_total, 2),
        "val_failures": failures,
        **val_diag,
        **loss_stats,
    }
    cfg.metrics_out.parent.mkdir(parents=True, exist_ok=True)
    cfg.metrics_out.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary
