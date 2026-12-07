"""CLI: import, inspect, prepare, run, queue, and score real PR experiments."""

import argparse
import asyncio
import json
from pathlib import Path
from uuid import uuid4

from evaluation.reviewbench.calibration import calibrate
from evaluation.reviewbench.compare import compare
from evaluation.reviewbench.dataset import dataset_summary, import_archive, load_cases
from evaluation.reviewbench.io import write_json
from evaluation.reviewbench.materialize import materialize
from evaluation.reviewbench.models import Experiment
from evaluation.reviewbench.runner import run_experiment
from evaluation.reviewbench.scoring import queue, score


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    importer = commands.add_parser("import")
    importer.add_argument("--archive", type=Path, required=True)
    importer.add_argument("--out", type=Path, required=True)
    inspect = commands.add_parser("inspect")
    inspect.add_argument("--dataset", type=Path, required=True)
    prepare = commands.add_parser("prepare")
    prepare.add_argument("--dataset", type=Path, required=True)
    prepare.add_argument(
        "--split", choices=["development", "calibration", "test"], default="development"
    )
    prepare.add_argument("--case-id")
    prepare.add_argument("--cache", type=Path, required=True)
    prepare.add_argument("--out", type=Path, required=True)
    prepare.add_argument("--limit", type=int)
    prepare.add_argument(
        "--context-policy",
        choices=["changed-head-files-v1", "changed-plus-neighbors-v2"],
        default="changed-plus-neighbors-v2",
    )
    runner = commands.add_parser("run")
    runner.add_argument("--dataset", type=Path, required=True)
    runner.add_argument("--prepared", type=Path, required=True)
    runner.add_argument("--config", type=Path, required=True)
    runner.add_argument("--out", type=Path, required=True)
    runner.add_argument("--limit", type=int)
    runner.add_argument("--allow-test", action="store_true")
    for command in ("queue", "score"):
        sub = commands.add_parser(command)
        sub.add_argument("--dataset", type=Path, required=True)
        sub.add_argument("--run", type=Path, required=True)
        sub.add_argument("--out", type=Path, required=True)
        if command == "score":
            sub.add_argument("--adjudication", type=Path, required=True)
    comparison = commands.add_parser("compare")
    comparison.add_argument("--reports", type=Path, nargs="+", required=True)
    comparison.add_argument("--out", type=Path, required=True)
    calibration = commands.add_parser("calibrate")
    calibration.add_argument("--report", type=Path, required=True)
    calibration.add_argument("--out", type=Path, required=True)
    calibration.add_argument("--minimum-precision", type=float, default=0.9)
    calibration.add_argument("--minimum-findings", type=int, default=20)
    args = parser.parse_args()
    if args.command == "import":
        lock = import_archive(args.archive, args.out)
        print(json.dumps({k: v for k, v in lock.items() if k != "source_hashes"}, indent=2))
    elif args.command == "inspect":
        print(json.dumps(dataset_summary(args.dataset), indent=2))
    elif args.command == "prepare":
        cases = sorted(
            (
                c
                for c in load_cases(args.dataset)
                if c.split == args.split and (not args.case_id or c.id == args.case_id)
            ),
            key=lambda c: c.id,
        )
        if args.limit is not None:
            if args.limit < 1:
                parser.error("limit must be positive")
            cases = cases[: args.limit]
        if not cases:
            parser.error("No cases selected")
        failures = []
        for case in cases:
            destination = args.out / f"{case.id}.json"
            if destination.exists():
                print(f"{case.id}: already prepared")
                continue
            try:
                materialize(case, args.cache, destination, context_policy=args.context_policy)
                print(f"{case.id}: prepared", flush=True)
            except Exception as exc:
                failures.append({"case_id": case.id, "error": str(exc)})
                print(f"{case.id}: preparation failed: {exc}", flush=True)
        if failures:
            write_json(args.out / f"preparation_errors.{uuid4().hex}.json", failures)
            raise SystemExit(1)
    elif args.command == "run":
        config = Experiment.model_validate_json(args.config.read_text())
        asyncio.run(
            run_experiment(
                args.dataset,
                args.prepared,
                args.out,
                config,
                limit=args.limit,
                allow_test=args.allow_test,
            )
        )
    elif args.command == "queue":
        queue(args.run, args.dataset, args.out)
    elif args.command == "score":
        report = score(args.run, args.dataset, args.adjudication, args.out)
        print(json.dumps(report["metrics"], indent=2))
    elif args.command == "compare":
        compare(args.reports, args.out)
    else:
        print(
            json.dumps(
                calibrate(args.report, args.out, args.minimum_precision, args.minimum_findings),
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
