"""Import a hash-verified ReviewBench archive without extracting executable files."""

import hashlib
import json
import tarfile
from pathlib import Path
from typing import Any

from evaluation.reviewbench.io import digest, read_jsonl, write_json, write_jsonl
from evaluation.reviewbench.models import Case, Reference, Split

REVISION = "86b8fd643e7bbcf41d1cdddd54cc450a420075d1"
ARCHIVE_SHA256 = "e9ef4619202bd614ad39708906a2eb04e3c65721fb5b07b81e4d4914071e2035"
ARCHIVE_URL = f"https://codeload.github.com/review-bench/ReviewBench/tar.gz/{REVISION}"
CATEGORIES = {"security", "correctness", "reliability", "performance", "api-architecture"}


def assign_split(repository: str) -> Split:
    """Group every PR from one repository; never split paired or repeated repo cases."""
    bucket = (
        int(
            hashlib.sha256(
                ("triagelens-reviewbench-v1:" + repository.lower()).encode()
            ).hexdigest(),
            16,
        )
        % 100
    )
    return "development" if bucket < 60 else "calibration" if bucket < 80 else "test"


def import_archive(archive: Path, destination: Path) -> dict[str, Any]:
    if digest(archive) != ARCHIVE_SHA256:
        raise ValueError("ReviewBench archive checksum mismatch")
    if destination.exists():
        raise ValueError("Dataset destination already exists; use a new version directory")
    cases: list[Case] = []
    references: list[Reference] = []
    source_hashes: dict[str, str] = {}
    with tarfile.open(archive) as source:

        def read(name: str) -> bytes:
            entry = source.getmember(f"ReviewBench-{REVISION}/{name}")
            if not entry.isfile() or entry.size > 20_000_000:
                raise ValueError("Unexpected dataset archive entry")
            stream = source.extractfile(entry)
            if stream is None:
                raise ValueError("Unreadable dataset archive entry")
            content = stream.read()
            source_hashes[name] = hashlib.sha256(content).hexdigest()
            return content

        manifest = json.loads(read("corpus/manifest.json"))
        for row in manifest:
            repository = row["nwo"]
            key = f"{repository.replace('/', '_')}_{row['pr_number']}-{row['head'][:8]}"
            case = Case(
                id=key,
                repository=repository,
                base=row["base"],
                head=row["head"],
                pr_number=row["pr_number"],
                split=assign_split(repository),
                language=row["language"],
                changed_files=row["files_changed"],
                changed_lines=row["lines_added"] + row["lines_removed"],
            )
            golden = json.loads(read(f"golden/{key}.json"))
            identity = golden["pr"]
            if (identity["base"], identity["head"], identity["pr_number"]) != (
                case.base,
                case.head,
                case.pr_number,
            ):
                raise ValueError("Reference and manifest revisions disagree")
            for index, finding in enumerate(golden["findings"]):
                if (
                    finding["tp_fp"] != "tp"
                    or finding["severity"] not in {"high", "medium"}
                    or finding["category"] not in CATEGORIES
                    or finding["scope"] != "introduced-by-pr"
                ):
                    continue
                references.append(
                    Reference(
                        id=f"{key}:{index}",
                        case_id=key,
                        file=finding["file"],
                        line_start=finding["start_line"],
                        line_end=finding["end_line"],
                        message=finding["message"],
                        severity=finding["severity"],
                        category=finding["category"],
                        context_required=finding["context_required"],
                        producer=finding["producer"],
                        justification=finding["tp_fp_justification"],
                    )
                )
            cases.append(case)
        license_text = read("LICENSE").decode()
    if len({c.id for c in cases}) != len(cases):
        raise ValueError("Duplicate case IDs")
    destination.mkdir(parents=True)
    write_jsonl(destination / "cases.jsonl", cases)
    write_jsonl(destination / "private" / "references.jsonl", references)
    (destination / "UPSTREAM_LICENSE").write_text(license_text)
    lock = {
        "schema_version": 1,
        "source": ARCHIVE_URL,
        "revision": REVISION,
        "archive_sha256": ARCHIVE_SHA256,
        "cases_sha256": digest(destination / "cases.jsonl"),
        "references_sha256": digest(destination / "private" / "references.jsonl"),
        "source_hashes": source_hashes,
        "cases": len(cases),
        "references": len(references),
        "scope": "introduced high/medium security, correctness, reliability, performance, API bugs",
        "ground_truth": "upstream reference labels, incomplete and not independently revalidated",
        "split_policy": "repository-grouped SHA256, 60/20/20 hash buckets, v1",
        "contamination": "public data; pretraining exposure cannot be excluded",
    }
    write_json(destination / "dataset.lock.json", lock)
    return lock


def load_dataset(root: Path) -> tuple[list[Case], list[Reference]]:
    lock = json.loads((root / "dataset.lock.json").read_text())
    if (
        digest(root / "cases.jsonl") != lock["cases_sha256"]
        or digest(root / "private" / "references.jsonl") != lock["references_sha256"]
    ):
        raise ValueError("Dataset changed after import")
    cases = read_jsonl(root / "cases.jsonl", Case)
    references = read_jsonl(root / "private" / "references.jsonl", Reference)
    return cases, references


def load_cases(root: Path) -> list[Case]:
    """Reviewer path deliberately never opens the private references."""
    lock = json.loads((root / "dataset.lock.json").read_text())
    if digest(root / "cases.jsonl") != lock["cases_sha256"]:
        raise ValueError("Case manifest changed after import")
    return read_jsonl(root / "cases.jsonl", Case)


def dataset_summary(root: Path) -> dict[str, Any]:
    cases, refs = load_dataset(root)
    return {
        "cases": len(cases),
        "references": len(refs),
        "splits": {
            s: sum(c.split == s for c in cases) for s in ("development", "calibration", "test")
        },
        "multi_file_cases": sum(c.changed_files > 1 for c in cases),
        "large_cases_over_300_lines": sum(c.changed_lines > 300 for c in cases),
        "languages": sorted({c.language for c in cases}),
        "context": {
            s: sum(r.context_required == s for r in refs)
            for s in sorted({r.context_required for r in refs})
        },
        "reviewed_clean": sum(c.reviewed_clean for c in cases),
        "reference_counts_by_split": {
            s: sum(r.case_id in {c.id for c in cases if c.split == s} for r in refs)
            for s in ("development", "calibration", "test")
        },
    }
