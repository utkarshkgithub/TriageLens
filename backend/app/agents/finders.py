"""Parallel independent finders; SAST evidence is visible only to A."""

import asyncio

from app.llm.prompts import AgentRole, build_finder_suffix, build_shared_prefix
from app.llm.vllm_client import InferenceFailure, VLLMClient
from app.pipeline.ast_extractor import DEFAULT_REVIEW_RULES
from app.schemas import (
    CleanedHunk,
    DepthMode,
    FinderBatch,
    FinderCandidate,
    FinderOutput,
    InferenceError,
    InferenceUsage,
    ReviewBundle,
)

MODES: dict[DepthMode, list[AgentRole]] = {
    DepthMode.QUICK: ["A"],
    DepthMode.STANDARD: ["A", "B", "C"],
    DepthMode.DEEP: ["A", "B", "C", "D"],
}


def active_roles(bundle: ReviewBundle, *, single: bool, skip_empty_rules: bool) -> list[AgentRole]:
    if single:
        return ["A"]
    roles = list(MODES[bundle.depth_mode])
    if skip_empty_rules and bundle.review_rules.strip() in {"", DEFAULT_REVIEW_RULES}:
        roles = [role for role in roles if role != "C"]
    return roles


def _candidate_in_hunks(finding: FinderCandidate, hunks: list[CleanedHunk]) -> bool:
    return any(
        h.file == finding.file
        and h.line_start <= finding.line_end
        and finding.line_start <= h.line_end
        for h in hunks
    )


async def run_finders(
    bundle: ReviewBundle, client: VLLMClient, *, single: bool = False
) -> FinderBatch:
    prefix = build_shared_prefix(bundle)
    finder_model = client.settings.finder_model or None
    hunk_files = {h.file for h in bundle.hunks}
    allowed_ranges = ", ".join(f"{h.file}:{h.line_start}-{h.line_end}" for h in bundle.hunks)

    async def run(role: AgentRole) -> FinderBatch:
        try:
            prompt = prefix + build_finder_suffix(role, bundle.sast_hints if role == "A" else None)
            output, usage = await client.generate(
                prompt,
                FinderOutput,
                stage="finder",
                role=role,
                model=finder_model,
            )
            usages: list[InferenceUsage] = [usage]
            if len(output.findings) > client.settings.max_candidates_per_agent:
                raise InferenceFailure(
                    InferenceError(
                        stage="finder",
                        role=role,
                        code="budget",
                        message="Finder exceeded the configured candidate limit",
                    )
                )
            out_of_hunk = [f for f in output.findings if not _candidate_in_hunks(f, bundle.hunks)]
            if out_of_hunk and all(f.file in hunk_files for f in out_of_hunk):
                # Retry once when all files are in-diff so AST line drift (e.g. declarations above hunk) self-corrects.
                retry_prompt = (
                    prompt
                    + f"\nYour previous output cited lines outside the changed hunks. "
                    f"Every finding's file and line_start..line_end MUST overlap one of [{allowed_ranges}]. "
                    'Re-emit FinderOutput JSON strictly inside those ranges, or return {"findings": []}.\n'
                )
                output, retry_usage = await client.generate(
                    retry_prompt,
                    FinderOutput,
                    stage="finder",
                    role=role,
                    model=finder_model,
                )
                usages.append(retry_usage)
                if len(output.findings) > client.settings.max_candidates_per_agent:
                    raise InferenceFailure(
                        InferenceError(
                            stage="finder",
                            role=role,
                            code="budget",
                            message="Finder exceeded the configured candidate limit",
                        )
                    )
            findings = []
            # Canonical IDs and source tags are assigned by the host, never trusted to the model.
            for index, finding in enumerate(output.findings):
                if not _candidate_in_hunks(finding, bundle.hunks):
                    raise InferenceFailure(
                        InferenceError(
                            stage="finder",
                            role=role,
                            code="invalid_output",
                            message="Finder returned a location outside the reviewed diff",
                        )
                    )
                findings.append(
                    finding.model_copy(
                        update={"source_agent": role, "finding_id": f"{role}-{index + 1}"}
                    )
                )
            return FinderBatch(output=FinderOutput(findings=findings), usage=usages)
        except InferenceFailure as exc:
            return FinderBatch(errors=[exc.error])

    roles = active_roles(
        bundle,
        single=single,
        skip_empty_rules=client.settings.skip_empty_rules_agent,
    )
    batches = await asyncio.gather(*(run(r) for r in roles))
    return FinderBatch(
        output=FinderOutput(findings=[f for b in batches for f in b.output.findings]),
        usage=[u for b in batches for u in b.usage],
        errors=[e for b in batches for e in b.errors],
    )
