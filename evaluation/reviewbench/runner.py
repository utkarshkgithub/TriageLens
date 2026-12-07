"""Immutable experiments against the real pipeline, with no publisher or application DB."""

import asyncio
import hashlib
import os
import platform
import random
import time
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Literal

import httpx
from app.agents.dedupe_rank import dedupe_rank
from app.agents.finders import active_roles, run_finders
from app.agents.verifier import verify_candidates
from app.config import Settings
from app.llm.prompts import AgentRole, build_finder_suffix, build_shared_prefix
from app.llm.vllm_client import VLLMClient
from app.pipeline.stage0 import Stage0
from app.schemas import CleanedHunk, FinderCandidate, ReviewBundle
from pydantic import BaseModel, SecretStr

from evaluation.reviewbench.dataset import load_cases
from evaluation.reviewbench.io import digest, write_json
from evaluation.reviewbench.models import Case, Experiment, Outcome, Prediction, Prepared

ACTIVE_CALL: ContextVar[dict[str, Any] | None] = ContextVar("evaluation_call", default=None)
RULES_PATH = Path(__file__).resolve().parents[2] / "backend/app/semgrep_rules"


async def capture_response(response: httpx.Response) -> None:
    record = ACTIVE_CALL.get()
    if record is None:
        return
    await response.aread()
    try:
        data = response.json()
        record["raw_response"] = data
        record["raw_usage"] = data.get("usage") or {}
    except ValueError:
        record["invalid_response"] = True


class RecordingClient(VLLMClient):
    """Save exact prompts, validated responses, usage, and safe error codes."""

    def __init__(self, settings: Settings, client: httpx.AsyncClient) -> None:
        super().__init__(settings, client)
        self.records: list[dict[str, Any]] = []

    async def generate[T: BaseModel](
        self,
        prompt: str,
        schema: type[T],
        *,
        stage: Any,
        role: str,
        model: str | None = None,
    ) -> Any:
        record: dict[str, Any] = {
            "stage": stage,
            "role": role,
            "model": model or self.settings.vllm_model,
            "prompt": prompt,
            "schema": schema.model_json_schema(),
        }
        self.records.append(record)
        token = ACTIVE_CALL.set(record)
        try:
            result, usage = await super().generate(
                prompt, schema, stage=stage, role=role, model=model
            )
            record.update(response=result.model_dump(mode="json"), usage=usage.model_dump())
            return result, usage
        except Exception as exc:
            record["error"] = type(exc).__name__
            raise
        finally:
            ACTIVE_CALL.reset(token)


def code_fingerprint() -> str:
    root = Path(__file__).resolve().parents[2]
    paths = sorted((root / "backend" / "app").rglob("*.py"))
    paths += sorted((root / "evaluation" / "reviewbench").glob("*.py"))
    paths += sorted((root / "backend" / "app" / "semgrep_rules").rglob("*.yml"))
    paths += [root / "backend" / "uv.lock"]
    value = hashlib.sha256()
    for path in paths:
        value.update(str(path.relative_to(root)).encode())
        value.update(path.read_bytes())
    return value.hexdigest()


def _sub_bundle(bundle: ReviewBundle, hunks: list[CleanedHunk]) -> ReviewBundle:
    ast_chunks = [
        c
        for c in bundle.ast_chunks
        if any(
            h.file == c.file and h.line_start <= c.line_end and c.line_start <= h.line_end
            for h in hunks
        )
    ]
    sast_hints = [
        s
        for s in bundle.sast_hints
        if any(
            h.file == s.file and h.line_start <= s.line_end and s.line_start <= h.line_end
            for h in hunks
        )
    ]
    return bundle.model_copy(
        update={"hunks": hunks, "ast_chunks": ast_chunks, "sast_hints": sast_hints}
    )


def _prompt_chars(bundle: ReviewBundle, roles: list[AgentRole]) -> dict[AgentRole, int]:
    prefix = build_shared_prefix(bundle)
    return {
        role: len(prefix + build_finder_suffix(role, bundle.sast_hints if role == "A" else None))
        for role in roles
    }


def _partition_bundle(
    bundle: ReviewBundle, roles: list[AgentRole], char_limit: int
) -> list[ReviewBundle]:
    if not bundle.hunks or max(_prompt_chars(bundle, roles).values()) <= char_limit:
        return [bundle]
    batches: list[ReviewBundle] = []
    current: list[CleanedHunk] = []
    for hunk in bundle.hunks:
        if current:
            candidate = _sub_bundle(bundle, [*current, hunk])
            if max(_prompt_chars(candidate, roles).values()) <= char_limit:
                current.append(hunk)
                continue
            batches.append(_sub_bundle(bundle, current))
        current = [hunk]
    if current:
        batches.append(_sub_bundle(bundle, current))
    return batches


async def review_case(
    prepared: Prepared,
    config: Experiment,
    settings: Settings,
    http: httpx.AsyncClient,
    trace: dict[str, Any],
) -> list[Prediction]:
    bundle = await Stage0(settings).run(prepared.source)
    trace["bundle"] = bundle.model_dump(mode="json")
    roles = active_roles(
        bundle,
        single=config.mode != "multi_verified",
        skip_empty_rules=config.skip_empty_rules_agent,
    )
    char_limit = min(
        config.prompt_max_chars, max(1000, (config.max_model_len - config.max_tokens) * 3)
    )
    sub_bundles = _partition_bundle(bundle, roles, char_limit) if bundle.hunks else [bundle]
    trace["context_budget"] = {
        "character_limit": char_limit,
        "policy": "existing client character heuristic, not an exact token count",
        "batch_count": len(sub_bundles),
        "finder_prompt_characters": _prompt_chars(bundle, roles),
        "batch_max_prompt_characters": [
            max(_prompt_chars(sub, roles).values()) for sub in sub_bundles
        ],
    }
    if bundle.sast_status != "completed" or bundle.warnings:
        trace["errors"].extend(bundle.warnings or [f"SAST {bundle.sast_status}"])
    if config.mode == "sast":
        return [
            Prediction(
                id=f"sast-{i}",
                file=h.file,
                line_start=h.line_start,
                line_end=h.line_end,
                message=h.message,
                category=h.cwe_id or h.rule_id,
                score=100,
                source="semgrep",
            )
            for i, h in enumerate(bundle.sast_hints)
        ]
    client = RecordingClient(settings, http)
    trace["calls"] = client.records
    if not bundle.hunks:
        return []
    all_candidates: list[FinderCandidate] = []
    finder_traces = []
    for batch_index, sub in enumerate(sub_bundles):
        batch = await run_finders(sub, client, single=config.mode != "multi_verified")
        finder_traces.append(batch.model_dump(mode="json"))
        trace["errors"].extend(e.code for e in batch.errors)
        for candidate in batch.output.findings:
            if len(sub_bundles) > 1:
                candidate = candidate.model_copy(
                    update={"finding_id": f"b{batch_index + 1}-{candidate.finding_id}"}
                )
            all_candidates.append(candidate)
    trace["finder"] = (
        finder_traces[0]
        if len(finder_traces) == 1
        else {
            "batches": finder_traces,
            "findings": [c.model_dump(mode="json") for c in all_candidates],
        }
    )
    if config.mode == "single":
        return [
            Prediction(
                id=c.finding_id,
                file=c.file,
                line_start=c.line_start,
                line_end=c.line_end,
                message=c.reasoning,
                category=c.category,
                score=c.confidence,
                source=c.source_agent,
            )
            for c in all_candidates
        ]
    verified = await verify_candidates(bundle, all_candidates, client)
    trace["verifier"] = verified.model_dump(mode="json")
    trace["errors"].extend(e.code for e in verified.errors)
    ranked = dedupe_rank(verified.findings)
    trace["ranked"] = [f.model_dump(mode="json") for f in ranked]
    # Raw candidates and verification outcomes remain in the trace before deduplication.
    return [
        Prediction(
            id=f.candidate.finding_id,
            file=f.candidate.file,
            line_start=f.candidate.line_start,
            line_end=f.candidate.line_end,
            message=f.candidate.reasoning,
            category=f.candidate.category,
            score=f.verification.calibrated_confidence,
            source=f.candidate.source_agent,
            verdict=f.verification.verdict,
            pre_existing=f.verification.pre_existing,
        )
        for f in ranked
    ]


async def run_experiment(
    dataset: Path,
    prepared_root: Path,
    output: Path,
    config: Experiment,
    *,
    limit: int | None = None,
    allow_test: bool = False,
) -> None:
    if config.split == "test" and not allow_test:
        raise ValueError("Final test requires --allow-test; tune on development data")
    if limit is not None and limit < 1:
        raise ValueError("limit must be positive")
    cases = sorted((c for c in load_cases(dataset) if c.split == config.split), key=lambda c: c.id)
    if config.case_ids:
        requested = set(config.case_ids)
        if not requested.issubset({c.id for c in cases}):
            raise ValueError("Requested case IDs are absent from the selected split")
        cases = [c for c in cases if c.id in requested]
    if limit:
        cases = cases[:limit]
    if not cases:
        raise ValueError("No cases selected")
    # A new directory is the experiment lock. Interrupted runs retain partial evidence.
    await asyncio.to_thread(output.mkdir, parents=True, exist_ok=False)
    options: dict[str, Any] = {"_env_file": None}
    settings = Settings(
        **options,
        app_env="test",
        vllm_base_url=os.environ.get("VLLM_BASE_URL", "http://127.0.0.1:8001/v1"),
        vllm_api_key=SecretStr(os.environ.get("VLLM_API_KEY", "")),
        vllm_model=config.model,
        finder_model=config.finder_model or "",
        verifier_model=config.verifier_model or "",
        vllm_schema_mode=config.schema_mode,
        vllm_disable_thinking=config.disable_thinking,
        vllm_max_model_len=config.max_model_len,
        vllm_max_tokens=config.max_tokens,
        vllm_json_fallback=True,
        prompt_max_chars=config.prompt_max_chars,
        vllm_timeout_seconds=config.request_timeout_seconds,
        github_publish_enabled=False,
        storage_enabled=False,
        sandbox_test_enabled=False,
        lora_enabled=False,
        demo_replay_mode=False,
        enforce_style_diff=False,
        ast_max_lines=200,
        max_candidates_per_agent=20,
        verifier_concurrency=config.verifier_concurrency,
        verifier_max_lookups=config.verifier_max_lookups,
        skip_empty_rules_agent=config.skip_empty_rules_agent,
        semgrep_timeout_seconds=5,
        semgrep_rules_path=RULES_PATH,
    )
    # Explicit configuration overrides environment flags that could otherwise mutate production.
    run = {
        "schema_version": 1,
        "config": config.model_dump(mode="json"),
        "dataset_lock_sha256": digest(dataset / "dataset.lock.json"),
        "cases": [c.model_dump(mode="json") for c in cases],
        "code_sha256": code_fingerprint(),
        "pipeline_settings": settings.model_dump(
            mode="json",
            include={
                "ast_max_lines",
                "finder_model",
                "verifier_model",
                "max_candidates_per_agent",
                "verifier_concurrency",
                "verifier_max_lookups",
                "skip_empty_rules_agent",
                "vllm_timeout_seconds",
                "semgrep_timeout_seconds",
                "enforce_style_diff",
                "sandbox_test_enabled",
                "github_publish_enabled",
                "storage_enabled",
                "lora_enabled",
            },
        ),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "context_policy": config.context_policy,
        "selection": "sorted case IDs, first N if limited",
        "limit": limit,
        "completion_tokens": "measured from endpoint usage when provided",
        "model_revision": "operator declaration; verify against serving deployment",
        "status": "running",
    }
    write_json(output / "run.json", run)
    async with httpx.AsyncClient(event_hooks={"response": [capture_response]}) as http:
        if config.mode != "sast":
            endpoint = settings.vllm_base_url.rstrip("/")
            key = settings.vllm_api_key.get_secret_value()
            response = await http.get(
                endpoint + "/models",
                headers={"Authorization": f"Bearer {key}"} if key else {},
                timeout=30,
            )
            response.raise_for_status()
            models = response.json()["data"]
            served_ids = {m.get("id") for m in models}
            required_models = {config.model, config.finder_model, config.verifier_model} - {
                None,
                "",
            }
            if not required_models.issubset(served_ids):
                raise ValueError("Configured model is not served")
            write_json(output / "served_models.json", models)
        for repeat in range(config.repeats):
            order = list(cases)
            random.Random(repeat).shuffle(order)
            for case in order:
                await _run_one(case, repeat, prepared_root, output, config, settings, http)
    write_json(
        output / "finished.json",
        {"status": "finished", "cases": len(cases), "repeats": config.repeats},
    )


async def _run_one(
    case: Case,
    repeat: int,
    prepared_root: Path,
    output: Path,
    config: Experiment,
    settings: Settings,
    http: httpx.AsyncClient,
) -> None:
    key = f"{case.id}--{repeat}"
    start = time.perf_counter()
    trace: dict[str, Any] = {"errors": [], "calls": []}
    status: Literal["complete", "incomplete", "error"] = "complete"
    predictions: list[Prediction] = []
    try:
        path = prepared_root / f"{case.id}.json"
        prepared = Prepared.model_validate_json(path.read_text())
        if (
            prepared.case_id != case.id
            or prepared.source.context.base_sha != case.base
            or prepared.source.context.head_sha != case.head
            or prepared.source.context.repo_full_name != case.repository
        ):
            raise ValueError("Prepared case identity mismatch")
        if prepared.context_policy != config.context_policy:
            raise ValueError("Prepared context policy mismatch")
        if hashlib.sha256(prepared.source.diff.encode()).hexdigest() != prepared.diff_sha256:
            raise ValueError("Prepared diff checksum mismatch")
        trace["prepared_sha256"] = digest(path)
        async with asyncio.timeout(config.timeout_seconds):
            predictions = await review_case(prepared, config, settings, http, trace)
        if trace["errors"]:
            status = "incomplete"
    except Exception as exc:
        status = "error"
        trace["errors"].append(type(exc).__name__)
    calls = trace["calls"]
    usages = [c["usage"] for c in calls if "usage" in c]
    write_json(output / "traces" / f"{key}.json", trace)
    result = Outcome(
        case_id=case.id,
        repeat=repeat,
        status=status,
        findings=predictions,
        latency_ms=(time.perf_counter() - start) * 1000,
        prompt_tokens=sum(c.get("raw_usage", {}).get("prompt_tokens", 0) for c in calls)
        if all("prompt_tokens" in c.get("raw_usage", {}) for c in calls)
        else None,
        # Count endpoint usage even if schema validation failed after generation.
        completion_tokens=sum(c.get("raw_usage", {}).get("completion_tokens", 0) for c in calls)
        if all("completion_tokens" in c.get("raw_usage", {}) for c in calls)
        else None,
        cached_tokens=sum(u["cached_tokens"] or 0 for u in usages)
        if any(u["cached_tokens"] is not None for u in usages)
        else None,
        attempted_calls=len(calls),
        valid_calls=len(usages),
        errors=trace["errors"],
        trace_file=f"traces/{key}.json",
    )
    write_json(output / "outcomes" / f"{key}.json", result.model_dump(mode="json"))
    print(f"{case.id} repeat={repeat} status={status} findings={len(predictions)}", flush=True)
