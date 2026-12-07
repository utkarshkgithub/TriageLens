"""Generate the 4 Brick 4 ablation charts comparing Base 8B and LoRA 8B on held-out metrics."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt


def _load(path: Path) -> dict[str, Any]:
    return dict(json.loads(path.read_text(encoding="utf-8")))


def _pct(value: float) -> float:
    return round(100.0 * value, 2)


def _save_fig(fig: Any, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.tight_layout()
    fig.savefig(path, dpi=180)
    plt.close(fig)


def plot_single_vs_multi(
    *,
    single_base: dict[str, Any] | None,
    multi_base: dict[str, Any],
    single_lora: dict[str, Any] | None,
    multi_lora: dict[str, Any],
    out_path: Path,
) -> None:
    configs: list[tuple[str, dict[str, Any], str]] = []
    if single_base:
        configs.append(("Single (Base 8B)", single_base, "#94a3b8"))
    configs.append(("Multi + Verifier (Base 8B)", multi_base, "#64748b"))
    if single_lora:
        configs.append(("Single (LoRA 8B)", single_lora, "#38bdf8"))
    configs.append(("Multi + Verifier (LoRA 8B)", multi_lora, "#0f766e"))

    metric_keys = [
        ("Precision", lambda d: _pct(d["precision"])),
        ("Recall", lambda d: _pct(d["recall"])),
        ("F1 (@80)", lambda d: _pct(d["f1"])),
        ("FPR", lambda d: _pct(d["fpr"])),
        ("CWE Top-1", lambda d: _pct(d["cwe_accuracy"])),
        ("Verifier Spec.", lambda d: _pct(d["verifier_specificity"])),
    ]

    fig, ax = plt.subplots(figsize=(10.5, 5.2))
    x_positions = list(range(len(metric_keys)))
    width = 0.8 / max(1, len(configs))

    for idx, (label, data, color) in enumerate(configs):
        vals = [fn(data) for _, fn in metric_keys]
        offsets = [x + (idx - (len(configs) - 1) / 2) * width for x in x_positions]
        bars = ax.bar(offsets, vals, width=width * 0.90, label=label, color=color)
        for bar, val in zip(bars, vals, strict=True):
            lbl = "0%" if val == 0 else f"{val:.1f}%"
            ax.text(
                bar.get_x() + bar.get_width() / 2,
                val + 1.2,
                lbl,
                ha="center",
                va="bottom",
                fontsize=7.2,
            )

    ax.set_xticks(x_positions)
    ax.set_xticklabels([name for name, _ in metric_keys], fontsize=10)
    ax.set_ylim(0, 114)
    ax.set_ylabel("Percentage (%)", fontsize=10)
    ax.set_title("Single-Agent vs Multi-Agent + Adversarial Verifier (Held-Out Set)", fontsize=11)
    ax.grid(axis="y", linestyle="--", alpha=0.35)
    ax.legend(frameon=False, ncol=2, fontsize=9)
    _save_fig(fig, out_path)


def plot_base_vs_lora_vs_teacher(
    *,
    multi_base: dict[str, Any],
    multi_lora: dict[str, Any],
    teacher: dict[str, Any] | None,
    out_path: Path,
) -> None:
    series: list[tuple[str, dict[str, Any], str]] = [
        ("Base 8B (Qwen2.5-Coder)", multi_base, "#64748b"),
        ("BF16 LoRA 8B (TriageLens)", multi_lora, "#0f766e"),
    ]
    if teacher is not None:
        series.append(("Frontier Teacher API", teacher, "#d97706"))

    metrics_spec = [
        ("Precision", lambda d: _pct(d["precision"])),
        ("Recall", lambda d: _pct(d["recall"])),
        ("F1 (@80)", lambda d: _pct(d["f1"])),
        ("Specificity (1-FPR)", lambda d: _pct(1.0 - d["fpr"])),
        ("CWE Top-1", lambda d: _pct(d["cwe_accuracy"])),
        ("Verifier Spec.", lambda d: _pct(d["verifier_specificity"])),
    ]

    fig, ax = plt.subplots(figsize=(10.5, 5.2))
    x_pos = list(range(len(metrics_spec)))
    width = 0.72 / len(series)

    for idx, (label, data, color) in enumerate(series):
        vals = [fn(data) for _, fn in metrics_spec]
        offsets = [x + (idx - (len(series) - 1) / 2) * width for x in x_pos]
        bars = ax.bar(offsets, vals, width=width * 0.92, label=label, color=color)
        for bar, val in zip(bars, vals, strict=True):
            ax.text(
                bar.get_x() + bar.get_width() / 2,
                val + 1.2,
                f"{val:.1f}%",
                ha="center",
                va="bottom",
                fontsize=8,
            )

    if teacher is None:
        ax.text(
            0.99,
            0.97,
            "Frontier Teacher eval deferred (--teacher not supplied)",
            transform=ax.transAxes,
            ha="right",
            va="top",
            fontsize=8.5,
            bbox={"boxstyle": "round,pad=0.3", "facecolor": "#fef3c7", "edgecolor": "#f59e0b"},
        )

    ax.set_xticks(x_pos)
    ax.set_xticklabels([name for name, _ in metrics_spec], fontsize=9.5)
    ax.set_ylim(0, 114)
    ax.set_ylabel("Percentage (%)")
    ax.set_title("Base 8B vs Fine-Tuned BF16 LoRA 8B (Same Held-Out Split)")
    ax.grid(axis="y", linestyle="--", alpha=0.35)
    ax.legend(loc="upper left", frameon=False)
    _save_fig(fig, out_path)


def plot_confidence_curve(
    *,
    multi_base: dict[str, Any],
    multi_lora: dict[str, Any],
    out_path: Path,
) -> None:
    thresholds = ["40", "60", "80", "90"]
    t_nums = [int(t) for t in thresholds]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.0, 4.6))
    for label, data, ls, color in (
        ("Base 8B", multi_base, "--", "#64748b"),
        ("LoRA 8B", multi_lora, "-", "#0f766e"),
    ):
        curve = data["threshold_curve"]
        ax1.plot(
            t_nums,
            [_pct(curve[t]["f1"]) for t in thresholds],
            marker="o",
            linestyle=ls,
            color=color,
            linewidth=2.2,
            label=f"{label} F1",
        )
        ax1.plot(
            t_nums,
            [_pct(curve[t]["recall"]) for t in thresholds],
            marker="s",
            linestyle=":",
            color=color,
            alpha=0.8,
            linewidth=1.8,
            label=f"{label} Recall",
        )
        ax2.plot(
            t_nums,
            [_pct(curve[t]["fpr"]) for t in thresholds],
            marker="o",
            linestyle=ls,
            color=color,
            linewidth=2.2,
            label=f"{label} FPR",
        )
        ax2.plot(
            t_nums,
            [_pct(curve[t]["precision"]) for t in thresholds],
            marker="^",
            linestyle=":",
            color=color,
            alpha=0.85,
            linewidth=1.8,
            label=f"{label} Precision",
        )

    for ax in (ax1, ax2):
        ax.axvline(80, color="#dc2626", linestyle="-.", linewidth=1.3, alpha=0.75, label="PR gate (80)")
        ax.set_xticks(t_nums)
        ax.set_xlim(36, 94)
        ax.set_xlabel("Confidence Threshold", fontsize=9.5)
        ax.set_ylabel("Percentage (%)", fontsize=9.5)
        ax.set_ylim(0, 108)
        ax.tick_params(labelsize=9)
        ax.grid(True, linestyle="--", alpha=0.35)
        ax.legend(
            loc="upper center",
            bbox_to_anchor=(0.5, -0.20),
            ncol=3,
            frameon=False,
            fontsize=8.2,
        )

    ax1.set_title("F1 & Recall vs Threshold (40 -> 90)", fontsize=10.5)
    ax2.set_title("Precision & FPR vs Threshold (40 -> 90)", fontsize=10.5)
    fig.suptitle("Confidence Threshold Calibration Curve (Held-Out Set)", fontsize=12)
    fig.set_size_inches(11.4, 5.4)
    _save_fig(fig, out_path)


def plot_latency_cost(
    *,
    single_base: dict[str, Any] | None,
    multi_base: dict[str, Any],
    single_lora: dict[str, Any] | None,
    multi_lora: dict[str, Any],
    teacher: dict[str, Any] | None,
    out_path: Path,
) -> None:
    entries: list[tuple[str, dict[str, Any], str]] = []
    if single_base:
        entries.append(("Single\nBase 8B", single_base, "#94a3b8"))
    entries.append(("Multi\nBase 8B", multi_base, "#64748b"))
    if single_lora:
        entries.append(("Single\nLoRA 8B", single_lora, "#38bdf8"))
    entries.append(("Multi\nLoRA 8B", multi_lora, "#0f766e"))
    if teacher:
        entries.append(("Teacher\nAPI", teacher, "#d97706"))

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.2, 4.7))
    x_pos = list(range(len(entries)))
    p50s = [d["p50_latency_ms"] / 1000.0 for _, d, _ in entries]
    p95s = [d["p95_latency_ms"] / 1000.0 for _, d, _ in entries]
    colors = [c for _, _, c in entries]

    w = 0.36
    b1 = ax1.bar([x - w / 2 for x in x_pos], p50s, width=w, color=colors, label="P50 (s)")
    b2 = ax1.bar([x + w / 2 for x in x_pos], p95s, width=w, color=colors, alpha=0.55, label="P95 (s)")
    for bar, val in zip([*b1, *b2], [*p50s, *p95s], strict=True):
        ax1.text(bar.get_x() + bar.get_width() / 2, val + 0.4, f"{val:.1f}s", ha="center", fontsize=8)

    ax1.set_xticks(x_pos)
    ax1.set_xticklabels([n for n, _, _ in entries], fontsize=9)
    ax1.set_ylabel("Seconds / Review", fontsize=9.5)
    ax1.set_title("End-to-End Review Latency (P50 / P95)", fontsize=10.5)
    ax1.set_ylim(0, max(p95s, default=10.0) * 1.22)
    ax1.tick_params(axis="y", labelsize=9)
    ax1.grid(axis="y", linestyle="--", alpha=0.35)
    ax1.legend(frameon=False, fontsize=8.5)

    json_valid = [d["json_validity_pct"] for _, d, _ in entries]
    b3 = ax2.bar(x_pos, json_valid, width=0.52, color=colors)
    for bar, val in zip(b3, json_valid, strict=True):
        ax2.text(bar.get_x() + bar.get_width() / 2, val + 0.5, f"{val:.2f}%", ha="center", fontsize=8.2)
    ax2.set_xticks(x_pos)
    ax2.set_xticklabels([n for n, _, _ in entries], fontsize=9)
    ax2.set_ylim(90, 102)
    ax2.set_ylabel("Schema-Valid JSON (%)", fontsize=9.5)
    ax2.set_title("Structured Output Reliability (Zero External API Fee)", fontsize=10.5)
    ax2.tick_params(axis="y", labelsize=9)
    ax2.grid(axis="y", linestyle="--", alpha=0.35)
    ax2.text(
        0.5,
        0.06,
        "Self-hosted on Modal L4 (bf16 + prefix cache + multi-LoRA): $0/token API spend",
        transform=ax2.transAxes,
        ha="center",
        va="bottom",
        fontsize=8,
        bbox={"boxstyle": "round,pad=0.3", "facecolor": "#ecfdf5", "edgecolor": "#10b981"},
    )
    _save_fig(fig, out_path)


def generate_all_plots(
    *,
    baseline_path: Path,
    lora_path: Path,
    out_dir: Path,
    single_base_path: Path | None = None,
    single_lora_path: Path | None = None,
    teacher_path: Path | None = None,
) -> list[Path]:
    multi_base = _load(baseline_path)
    multi_lora = _load(lora_path)
    default_single = baseline_path.parent / "single_agent_metrics.json"
    single_base = (
        _load(single_base_path)
        if single_base_path and single_base_path.exists()
        else (_load(default_single) if default_single.exists() else None)
    )
    default_lora_single = lora_path.parent / "lora_single_metrics.json"
    single_lora = (
        _load(single_lora_path)
        if single_lora_path and single_lora_path.exists()
        else (_load(default_lora_single) if default_lora_single.exists() else None)
    )
    teacher = _load(teacher_path) if teacher_path and teacher_path.exists() else None

    outputs = [
        out_dir / "ablation_single_vs_multi.png",
        out_dir / "ablation_base_vs_lora_vs_teacher.png",
        out_dir / "ablation_confidence_curve.png",
        out_dir / "ablation_latency_cost.png",
    ]
    plot_single_vs_multi(
        single_base=single_base,
        multi_base=multi_base,
        single_lora=single_lora,
        multi_lora=multi_lora,
        out_path=outputs[0],
    )
    plot_base_vs_lora_vs_teacher(
        multi_base=multi_base,
        multi_lora=multi_lora,
        teacher=teacher,
        out_path=outputs[1],
    )
    plot_confidence_curve(
        multi_base=multi_base,
        multi_lora=multi_lora,
        out_path=outputs[2],
    )
    plot_latency_cost(
        single_base=single_base,
        multi_base=multi_base,
        single_lora=single_lora,
        multi_lora=multi_lora,
        teacher=teacher,
        out_path=outputs[3],
    )
    return outputs


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--lora", type=Path, required=True)
    parser.add_argument("--single", type=Path, default=None)
    parser.add_argument("--lora-single", type=Path, default=None)
    parser.add_argument("--teacher", type=Path, default=None)
    parser.add_argument("--out-dir", type=Path, default=Path("evaluation/results/plots"))
    args = parser.parse_args()
    paths = generate_all_plots(
        baseline_path=args.baseline,
        lora_path=args.lora,
        out_dir=args.out_dir,
        single_base_path=args.single,
        single_lora_path=args.lora_single,
        teacher_path=args.teacher,
    )
    print(json.dumps({"generated_plots": [str(p) for p in paths]}, indent=2))


if __name__ == "__main__":
    main()
