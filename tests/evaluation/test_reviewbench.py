"""Evaluation integrity tests use synthetic contracts, never synthetic benchmark scores."""

import asyncio
import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest
from app.config import Settings
from app.schemas import FinderOutput, PRContext, PRSource
from pydantic import ValidationError

from evaluation.reviewbench.calibration import calibrate
from evaluation.reviewbench.compare import compare
from evaluation.reviewbench.dataset import assign_split, dataset_summary, load_cases, load_dataset
from evaluation.reviewbench.io import digest, write_json, write_jsonl
from evaluation.reviewbench.materialize import git, materialize
from evaluation.reviewbench.models import (
    Case,
    Experiment,
    Judgment,
    Outcome,
    Prediction,
    Prepared,
    Reference,
)
from evaluation.reviewbench.runner import (
    RecordingClient,
    capture_response,
    review_case,
    run_experiment,
)
from evaluation.reviewbench.scoring import queue, score

DATASET = Path(__file__).resolve().parents[2] / "evaluation/benchmarks/reviewbench/v1"


def config(**updates: Any) -> Experiment:
    return Experiment(
        name="integrity-test",
        model_revision="test-checkpoint",
        training_data_note="Synthetic contracts for unit tests only",
        **updates,
    )


def prediction(identifier: str, **updates: Any) -> Prediction:
    values = {
        "id": identifier,
        "file": "src/auth.py",
        "line_start": 10,
        "line_end": 11,
        "message": "Tenant condition omitted",
        "score": 90,
        "category": "security",
        "source": "A",
    }
    return Prediction.model_validate({**values, **updates})


@pytest.fixture
def experiment(tmp_path: Path) -> tuple[Path, Path, Path]:
    dataset, run, adjudication = tmp_path / "dataset", tmp_path / "run", tmp_path / "judge"
    cases = [
        Case(
            id=f"case{i}",
            repository=f"owner/repo{i}",
            base="a" * 40,
            head="b" * 40,
            pr_number=i + 1,
            split="development",
            language="Python",
            changed_files=3,
            changed_lines=400,
        )
        for i in range(2)
    ]
    refs = [
        Reference(
            id=f"ref{i}",
            case_id=f"case{i}",
            file="src/auth.py",
            line_start=10,
            line_end=11,
            message="Tenant condition omitted",
            severity="high",
            category="security",
            context_required="diff-plus-related-files",
            producer="test",
            justification="Synthetic test reference",
        )
        for i in range(2)
    ]
    write_jsonl(dataset / "cases.jsonl", cases)
    write_jsonl(dataset / "private/references.jsonl", refs)
    write_json(
        dataset / "dataset.lock.json",
        {
            "cases_sha256": digest(dataset / "cases.jsonl"),
            "references_sha256": digest(dataset / "private/references.jsonl"),
        },
    )
    write_json(
        run / "run.json",
        {
            "config": config().model_dump(mode="json"),
            "cases": [c.model_dump(mode="json") for c in cases],
            "dataset_lock_sha256": digest(dataset / "dataset.lock.json"),
        },
    )
    rows = [
        Outcome(
            case_id="case0",
            repeat=0,
            status="complete",
            latency_ms=10,
            findings=[prediction("correct"), prediction("wrong"), prediction("dup")],
            trace_file="traces/case0.json",
        ),
        Outcome(
            case_id="case1",
            repeat=0,
            status="error",
            latency_ms=20,
            errors=["TimeoutError"],
            trace_file="traces/case1.json",
        ),
    ]
    for row in rows:
        write_json(run / "outcomes" / f"{row.case_id}--0.json", row.model_dump(mode="json"))
    write_json(run / "finished.json", {"status": "finished"})
    queue(run, dataset, adjudication)
    return dataset, run, adjudication


def judgments(adjudication: Path, **overrides: Any) -> None:
    rows = [
        Judgment(
            case_id="case0",
            repeat=0,
            prediction_id="correct",
            label="match",
            reference_id="ref0",
            rationale="Exact root cause and location",
            adjudicator="human",
        ),
        Judgment(
            case_id="case0",
            repeat=0,
            prediction_id="wrong",
            label="false_positive",
            rationale="An existing guard disproves this",
            adjudicator="human",
        ),
        Judgment(
            case_id="case0",
            repeat=0,
            prediction_id="dup",
            label="duplicate",
            reference_id="ref0",
            rationale="Repeats the same underlying bug",
            adjudicator="human",
        ),
    ]
    if overrides:
        rows[1] = rows[1].model_copy(update=overrides)
    write_jsonl(adjudication / "judgments.jsonl", rows)


def test_real_dataset_complexity_and_repository_isolation() -> None:
    cases, refs = load_dataset(DATASET)
    summary = dataset_summary(DATASET)
    assert summary["cases"] == 219
    assert summary["references"] == 831
    assert summary["multi_file_cases"] == 203
    assert summary["large_cases_over_300_lines"] == 140
    assert summary["reviewed_clean"] == 0
    assert {c.split for c in cases} == {"development", "calibration", "test"}
    for repository in {c.repository for c in cases}:
        assert len({c.split for c in cases if c.repository == repository}) == 1
        assert assign_split(repository) == assign_split(repository.upper())
    assert all(r.severity in {"high", "medium"} for r in refs)


def test_reviewer_can_load_cases_without_labels(experiment: tuple[Path, Path, Path]) -> None:
    dataset, _, _ = experiment
    (dataset / "private/references.jsonl").unlink()
    assert len(load_cases(dataset)) == 2
    with pytest.raises(FileNotFoundError):
        load_dataset(dataset)


def test_dataset_modification_is_rejected(experiment: tuple[Path, Path, Path]) -> None:
    dataset, _, _ = experiment
    with (dataset / "cases.jsonl").open("a") as stream:
        stream.write("\n")
    with pytest.raises(ValueError, match="changed"):
        load_cases(dataset)


def test_finding_metrics_include_wrong_bugs_duplicates_and_failures(
    experiment: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    dataset, run, adjudication = experiment
    judgments(adjudication)
    report = score(run, dataset, adjudication, tmp_path / "report.json")
    metrics = report["metrics"]
    assert metrics["reference_precision"] == pytest.approx(1 / 3)
    assert metrics["reference_recall"] == 0.5
    assert metrics["duplicates"] == 1
    assert metrics["false_positive"] == 1
    assert metrics["completion_rate"] == 0.5
    assert metrics["false_comments_per_reviewed_clean_pr"] is None
    assert report["operational"]["errors"] == 1
    assert report["reference_recall_by"]["severity"]["high"]["recall"] == 0.5


def test_valid_unlisted_is_separate_from_reference_credit(
    experiment: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    dataset, run, adjudication = experiment
    judgments(adjudication, label="valid_unlisted")
    metrics = score(run, dataset, adjudication, tmp_path / "report.json")["metrics"]
    assert metrics["reference_precision"] == pytest.approx(1 / 3)
    assert metrics["adjudicated_precision"] == pytest.approx(2 / 3)


def test_missing_or_extra_judgments_rejected(
    experiment: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    dataset, run, adjudication = experiment
    write_jsonl(adjudication / "judgments.jsonl", [])
    with pytest.raises(ValueError, match="exactly one"):
        score(run, dataset, adjudication, tmp_path / "report.json")


def test_cross_case_match_rejected(experiment: tuple[Path, Path, Path], tmp_path: Path) -> None:
    dataset, run, adjudication = experiment
    judgments(adjudication, label="match", reference_id="ref1")
    with pytest.raises(ValueError, match="another case"):
        score(run, dataset, adjudication, tmp_path / "report.json")


def test_outcome_mutation_after_adjudication_rejected(
    experiment: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    dataset, run, adjudication = experiment
    judgments(adjudication)
    with (run / "outcomes/case0--0.json").open("a") as stream:
        stream.write("\n")
    with pytest.raises(ValueError, match="changed"):
        score(run, dataset, adjudication, tmp_path / "report.json")


def test_empty_review_has_undefined_precision_and_zero_recall(
    experiment: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    dataset, run, _ = experiment
    for path in (run / "outcomes").glob("*.json"):
        row = json.loads(path.read_text())
        row["findings"] = []
        path.write_text(json.dumps(row))
    adjudication = tmp_path / "empty-queue"
    queue(run, dataset, adjudication)
    write_jsonl(adjudication / "judgments.jsonl", [])
    metrics = score(run, dataset, adjudication, tmp_path / "empty-report.json")["metrics"]
    assert metrics["reference_precision"] is None
    assert metrics["reference_recall"] == 0


def test_final_test_requires_explicit_flag(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="allow-test"):
        asyncio.run(run_experiment(DATASET, tmp_path, tmp_path / "run", config(split="test")))


def test_run_is_immutable_and_missing_sources_remain_errors(
    experiment: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    dataset, _, _ = experiment
    destination = tmp_path / "missing-sources"
    asyncio.run(run_experiment(dataset, tmp_path / "absent", destination, config(mode="sast")))
    rows = [json.loads(p.read_text()) for p in (destination / "outcomes").glob("*.json")]
    assert len(rows) == 2
    assert all(r["status"] == "error" for r in rows)
    with pytest.raises(FileExistsError):
        asyncio.run(run_experiment(dataset, tmp_path, destination, config(mode="sast")))


def test_undefined_scores_and_invalid_paths_rejected() -> None:
    with pytest.raises(ValidationError):
        config(max_tokens=4096, max_model_len=4096)
    with pytest.raises(ValidationError):
        Reference(
            id="r",
            case_id="c",
            file="../labels.json",
            line_start=1,
            line_end=2,
            message="bad",
            severity="high",
            category="security",
            context_required="diff-only",
            producer="test",
            justification="test",
        )


def test_recording_client_counts_real_endpoint_usage_on_invalid_json() -> None:
    async def execute() -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "choices": [{"finish_reason": "stop", "message": {"content": "invalid JSON"}}],
                    "usage": {"prompt_tokens": 70, "completion_tokens": 12},
                },
            )

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler), event_hooks={"response": [capture_response]}
        ) as http:
            client = RecordingClient(Settings(_env_file=None), http)
            with pytest.raises(Exception, match="invalid schema"):
                await client.generate("review code", FinderOutput, stage="finder", role="A")
            assert client.records[0]["raw_usage"]["completion_tokens"] == 12
            assert "error" in client.records[0]

    asyncio.run(execute())


def test_git_disables_hooks_and_inherited_worktree(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: dict[str, Any] = {}

    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        seen.update(command=command, **kwargs)
        return subprocess.CompletedProcess(command, 0, b"ok", b"")

    monkeypatch.setenv("GIT_WORK_TREE", "/private")
    monkeypatch.setattr(subprocess, "run", fake_run)
    assert git(tmp_path, "status") == b"ok"
    assert "GIT_WORK_TREE" not in seen["env"]
    assert "core.hooksPath=/dev/null" in seen["command"]


def test_comparison_rejects_different_rosters(
    experiment: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    dataset, run, adjudication = experiment
    judgments(adjudication)
    first = tmp_path / "one.json"
    report = score(run, dataset, adjudication, first)
    report["case_counts"].pop()
    second = tmp_path / "two.json"
    write_json(second, report)
    with pytest.raises(ValueError, match="roster"):
        compare([first, second], tmp_path / "comparison.json")


def test_calibration_cannot_select_on_development_or_test(tmp_path: Path) -> None:
    for split in ("development", "test"):
        report = tmp_path / f"{split}.json"
        write_json(report, {"experiment": {"split": split}})
        with pytest.raises(ValueError, match="calibration split"):
            calibrate(report, tmp_path / "threshold.json", 0.9)


def test_calibration_rejects_tiny_perfect_sample_and_selects_recall(tmp_path: Path) -> None:
    report = tmp_path / "calibration.json"
    write_json(
        report,
        {
            "experiment": {"split": "calibration"},
            "metrics": {"completion_rate": 1},
            "threshold_curve": {
                "40": {"emitted": 60, "adjudicated_precision": 0.8, "reference_recall": 0.9},
                "80": {"emitted": 30, "adjudicated_precision": 0.93, "reference_recall": 0.7},
                "90": {"emitted": 1, "adjudicated_precision": 1, "reference_recall": 0.1},
            },
        },
    )
    result = calibrate(report, tmp_path / "threshold.json", 0.9, 20)
    assert result["threshold"] == 80


def test_final_reports_do_not_expose_threshold_curve(
    experiment: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    dataset, run, adjudication = experiment
    judgments(adjudication)
    # The case roster stays synthetic; only exercise the final-report policy here.
    run_data = json.loads((run / "run.json").read_text())
    run_data["config"]["split"] = "test"
    (run / "run.json").write_text(json.dumps(run_data))
    fresh = tmp_path / "test-queue"
    queue(run, dataset, fresh)
    (fresh / "judgments.jsonl").write_text((adjudication / "judgments.jsonl").read_text())
    report = score(run, dataset, fresh, tmp_path / "test-report.json")
    assert "threshold_curve" not in report


def test_real_stage0_through_verified_adapter_with_mocked_inference() -> None:
    source = PRSource.model_validate_json(
        (DATASET.parents[2] / "fixtures/auth_sqli_pr.json").read_text()
    )
    prepared = Prepared(
        case_id="integration",
        source=source,
        diff_sha256=hashlib.sha256(source.diff.encode()).hexdigest(),
    )
    payloads = []

    async def execute() -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content)
            payloads.append(payload)
            if payload["response_format"]["json_schema"]["name"] == "FinderOutput":
                content = {
                    "findings": [
                        {
                            "finding_id": "model-id",
                            "source_agent": "A",
                            "file": "auth/login.py",
                            "line_start": 2,
                            "line_end": 2,
                            "category": "security",
                            "cwe_id": "CWE-89",
                            "severity": "important",
                            "confidence": 90,
                            "reasoning": "Unsanitized uid interpolated into SQL",
                        }
                    ]
                }
            else:
                content = {
                    "finding_id": "A-1",
                    "verdict": "confirmed",
                    "refutation_attempt": "No parameter binding or guard exists in the function",
                    "calibrated_confidence": 90,
                    "severity": "important",
                    "pre_existing": False,
                }
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {"finish_reason": "stop", "message": {"content": json.dumps(content)}}
                    ],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 30},
                },
            )

        trace: dict[str, Any] = {"errors": [], "calls": []}
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler), event_hooks={"response": [capture_response]}
        ) as http:
            findings = await review_case(prepared, config(), Settings(_env_file=None), http, trace)
        assert trace["errors"] == []
        assert len(findings) == 1
        assert findings[0].id == "A-1"
        assert findings[0].verdict == "confirmed"
        assert len(trace["calls"]) == 2
        assert "ranked" in trace
        assert all("reference_id" not in p["messages"][0]["content"] for p in payloads)

    asyncio.run(execute())


def test_deleted_file_does_not_mark_review_incomplete() -> None:
    diff = (
        "diff --git a/old.py b/old.py\n"
        "deleted file mode 100644\n"
        "index 1234567..0000000\n"
        "--- a/old.py\n"
        "+++ /dev/null\n"
        "@@ -1,2 +0,0 @@\n"
        "-def old():\n"
        "-    return 1\n"
    )
    source = PRSource(
        context=PRContext(
            delivery_id="del-1",
            action="opened",
            repo_full_name="owner/repo",
            pr_number=1,
            base_sha="a" * 40,
            head_sha="b" * 40,
        ),
        diff=diff,
        files={},
    )
    prepared = Prepared(
        case_id="deleted-file",
        source=source,
        diff_sha256=hashlib.sha256(source.diff.encode()).hexdigest(),
    )

    async def execute() -> None:
        trace: dict[str, Any] = {"errors": [], "calls": []}
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: pytest.fail("No inference expected in sast"))
        ) as http:
            findings = await review_case(
                prepared, config(mode="sast"), Settings(_env_file=None), http, trace
            )
        assert findings == []
        assert trace["errors"] == []

    asyncio.run(execute())


def test_oversized_pr_partitions_into_hunk_batches_without_budget_error() -> None:
    body_a = "\n".join(f"    x_{i} = {i} * 123456789" for i in range(30))
    body_b = "\n".join(f"    y_{i} = {i} * 987654321" for i in range(30))
    file_a = f"def fa_0():\n{body_a}\n    return 0\n"
    file_b = f"def fb_0():\n{body_b}\n    return 0\n"
    diff = (
        "diff --git a/a.py b/a.py\n"
        "--- a/a.py\n"
        "+++ b/a.py\n"
        "@@ -1,2 +1,2 @@\n"
        "-def fa_0():\n"
        "+def fa_0(): # changed\n"
        "     x_0 = 0 * 123456789\n"
        "diff --git a/b.py b/b.py\n"
        "--- a/b.py\n"
        "+++ b/b.py\n"
        "@@ -1,2 +1,2 @@\n"
        "-def fb_0():\n"
        "+def fb_0(): # changed\n"
        "     y_0 = 0 * 987654321\n"
    )
    source = PRSource(
        context=PRContext(
            delivery_id="batch-1",
            action="opened",
            repo_full_name="owner/repo",
            pr_number=2,
            base_sha="a" * 40,
            head_sha="b" * 40,
        ),
        diff=diff,
        files={"a.py": file_a, "b.py": file_b},
    )
    prepared = Prepared(
        case_id="batched",
        source=source,
        diff_sha256=hashlib.sha256(source.diff.encode()).hexdigest(),
    )

    async def execute() -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content)
            prompt = payload["messages"][0]["content"]
            if payload["response_format"]["json_schema"]["name"] == "FinderOutput":
                target = "a.py" if '"a.py"' in prompt else "b.py"
                content = {
                    "findings": [
                        {
                            "finding_id": "model-id",
                            "source_agent": "A",
                            "file": target,
                            "line_start": 1,
                            "line_end": 1,
                            "category": "logic",
                            "severity": "important",
                            "confidence": 85,
                            "reasoning": f"Issue in {target}",
                        }
                    ]
                }
            else:
                data = json.loads(prompt.split("\n")[-1])
                content = {
                    "finding_id": data["candidate"]["finding_id"],
                    "verdict": "confirmed",
                    "refutation_attempt": "Confirmed in test",
                    "calibrated_confidence": 85,
                    "severity": "important",
                    "pre_existing": False,
                }
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {"finish_reason": "stop", "message": {"content": json.dumps(content)}}
                    ],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 30},
                },
            )

        trace: dict[str, Any] = {"errors": [], "calls": []}
        cfg = config(max_model_len=2048, max_tokens=512, prompt_max_chars=2000)
        assert cfg.timeout_seconds == 600
        assert cfg.request_timeout_seconds == 120
        assert cfg.verifier_concurrency == 8
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler), event_hooks={"response": [capture_response]}
        ) as http:
            findings = await review_case(prepared, cfg, Settings(_env_file=None), http, trace)
        assert trace["errors"] == []
        assert trace["context_budget"]["batch_count"] == 2
        assert {f.id for f in findings} == {"b1-A-1", "b2-A-1"}
        assert {f.file for f in findings} == {"a.py", "b.py"}

    asyncio.run(execute())


def test_materialize_neighbors_v2_and_runner_model_validation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    work = tmp_path / "repo"
    work.mkdir()
    for cmd in (
        ["git", "init", "-b", "main"],
        ["git", "config", "user.email", "test@example.com"],
        ["git", "config", "user.name", "Tester"],
    ):
        subprocess.run(cmd, cwd=work, check=True, capture_output=True)
    (work / "pkg").mkdir()
    (work / "pkg" / "helper.py").write_text("def clean(x):\n    return int(x)\n")
    (work / "pkg" / "app.py").write_text("from .helper import clean\ndef run(x):\n    return x\n")
    subprocess.run(["git", "add", "."], cwd=work, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "base"], cwd=work, check=True, capture_output=True)
    base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=work, text=True).strip()
    (work / "pkg" / "app.py").write_text(
        "from .helper import clean\ndef run(x):\n    return clean(x)\n"
    )
    subprocess.run(["git", "add", "."], cwd=work, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "head"], cwd=work, check=True, capture_output=True)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=work, text=True).strip()

    cache = tmp_path / "cache"
    repo_cache = cache / "owner_repo"
    repo_cache.parent.mkdir(parents=True)
    subprocess.run(
        ["git", "clone", "--bare", str(work), str(repo_cache)], check=True, capture_output=True
    )

    case = Case(
        id="local-case",
        repository="owner/repo",
        base=base,
        head=head,
        pr_number=1,
        split="development",
        language="Python",
        changed_files=1,
        changed_lines=2,
    )
    out = tmp_path / "prepared" / "local-case.json"
    out.parent.mkdir(parents=True)
    materialize(case, cache, out, context_policy="changed-plus-neighbors-v2")
    prepared = Prepared.model_validate_json(out.read_text())
    assert prepared.context_policy == "changed-plus-neighbors-v2"
    assert "pkg/helper.py" in prepared.source.context_files
    assert "def clean" in prepared.source.context_files["pkg/helper.py"]

    dataset = tmp_path / "ds"
    write_jsonl(dataset / "cases.jsonl", [case])
    write_jsonl(dataset / "private/references.jsonl", [])
    write_json(
        dataset / "dataset.lock.json",
        {
            "cases_sha256": digest(dataset / "cases.jsonl"),
            "references_sha256": digest(dataset / "private/references.jsonl"),
        },
    )
    real_async_client = httpx.AsyncClient

    def mock_client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        return real_async_client(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, json={"data": [{"id": "Qwen/Qwen3-8B-AWQ"}]})
            )
        )

    monkeypatch.setattr("evaluation.reviewbench.runner.httpx.AsyncClient", mock_client)
    with pytest.raises(ValueError, match="Configured model is not served"):
        asyncio.run(
            run_experiment(
                dataset,
                out.parent,
                tmp_path / "run-bad-model",
                config(
                    mode="multi_verified",
                    finder_model="missing-finder",
                    verifier_model="missing-verifier",
                ),
            )
        )
