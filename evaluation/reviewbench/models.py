"""Strict evaluator contracts, independent of the frozen Brick 2 metrics."""

from pathlib import PurePosixPath
from typing import Literal, Self

from app.schemas import Contract, PRSource, Span
from pydantic import Field, model_validator

Split = Literal["development", "calibration", "test"]
Mode = Literal["sast", "single", "single_verified", "multi_verified"]
ContextPolicy = Literal["changed-head-files-v1", "changed-plus-neighbors-v2"]


def safe_path(value: str) -> str:
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or not path.parts or "\\" in value:
        raise ValueError("Expected a relative repository path")
    return value


class Case(Contract):
    id: str = Field(pattern=r"^[A-Za-z0-9_.-]+$")
    repository: str = Field(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
    base: str = Field(pattern=r"^[a-f0-9]{40}$")
    head: str = Field(pattern=r"^[a-f0-9]{40}$")
    pr_number: int = Field(ge=1)
    split: Split
    language: str
    changed_files: int = Field(ge=0)
    changed_lines: int = Field(ge=0)
    # Absence of reference findings is not evidence that a PR is clean.
    reviewed_clean: bool = False


class Reference(Span):
    id: str
    case_id: str
    message: str = Field(min_length=1)
    severity: Literal["high", "medium", "low"]
    category: str
    context_required: str
    producer: str
    justification: str

    @model_validator(mode="after")
    def path(self) -> Self:
        safe_path(self.file)
        return self


class Prediction(Span):
    id: str
    message: str = Field(min_length=1)
    score: int = Field(ge=0, le=100)
    category: str
    source: str
    verdict: Literal["candidate", "confirmed", "refuted", "uncertain"] = "candidate"
    pre_existing: bool = False


class Prepared(Contract):
    case_id: str
    source: PRSource
    context_policy: ContextPolicy = "changed-plus-neighbors-v2"
    diff_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class Outcome(Contract):
    case_id: str
    repeat: int = Field(ge=0)
    status: Literal["complete", "incomplete", "error"]
    findings: list[Prediction] = Field(default_factory=list)
    latency_ms: float = Field(ge=0)
    prompt_tokens: int | None = Field(default=None, ge=0)
    completion_tokens: int | None = Field(default=None, ge=0)
    cached_tokens: int | None = Field(default=None, ge=0)
    attempted_calls: int = Field(default=0, ge=0)
    valid_calls: int = Field(default=0, ge=0)
    errors: list[str] = Field(default_factory=list)
    trace_file: str

    @model_validator(mode="after")
    def unique_findings(self) -> Self:
        if len({f.id for f in self.findings}) != len(self.findings):
            raise ValueError("Duplicate prediction IDs")
        return self


class Judgment(Contract):
    case_id: str
    repeat: int = Field(ge=0)
    prediction_id: str
    label: Literal["match", "duplicate", "valid_unlisted", "false_positive", "out_of_scope"]
    reference_id: str | None = None
    rationale: str = Field(min_length=10)
    adjudicator: str = Field(min_length=1)

    @model_validator(mode="after")
    def reference_required(self) -> Self:
        if (self.label in {"match", "duplicate"}) != (self.reference_id is not None):
            raise ValueError("Only matches and duplicates require a reference_id")
        return self


class Experiment(Contract):
    name: str = Field(pattern=r"^[A-Za-z0-9_.-]+$")
    mode: Mode = "single_verified"
    split: Split = "development"
    model: str = "Qwen/Qwen3-8B-AWQ"
    finder_model: str | None = None
    verifier_model: str | None = None
    model_revision: str = Field(min_length=1)
    context_policy: ContextPolicy = "changed-plus-neighbors-v2"
    repeats: int = Field(default=1, ge=1, le=20)
    case_ids: list[str] = Field(default_factory=list)
    threshold: int = Field(default=80, ge=0, le=100)
    timeout_seconds: float = Field(default=600, gt=0, le=3600)
    request_timeout_seconds: float = Field(default=120, gt=0, le=3600)
    verifier_concurrency: int = Field(default=8, ge=1, le=16)
    verifier_max_lookups: int = Field(default=2, ge=0, le=4)
    skip_empty_rules_agent: bool = True
    max_model_len: int = Field(default=16384, ge=1024)
    max_tokens: int = Field(default=4096, ge=256)
    prompt_max_chars: int = Field(default=100000, ge=1000)
    disable_thinking: bool = True
    schema_mode: Literal["response_format", "structured_outputs", "guided_json"] = "response_format"
    # Declaration, not an automatic claim that training contamination was excluded.
    training_data_note: str = Field(min_length=1)

    @model_validator(mode="after")
    def output_budget(self) -> Self:
        if self.max_tokens >= self.max_model_len:
            raise ValueError("max_tokens must leave space for the prompt")
        if self.mode != "sast" and "REPLACE" in self.model_revision.upper():
            raise ValueError("Replace the model revision placeholder before inference")
        return self
