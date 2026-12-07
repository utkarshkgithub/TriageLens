"""Bounded adversarial verification of exactly one candidate per request."""

import asyncio
import re

from app.llm.prompts import build_verifier_lookup_prompt, build_verifier_prompt
from app.llm.vllm_client import InferenceFailure, VLLMClient
from app.schemas import (
    FinderCandidate,
    InferenceError,
    InferenceUsage,
    ReviewBundle,
    VerificationBatch,
    VerifiedCandidate,
    VerifierLookup,
    VerifierOutput,
)


def _resolve_lookup(
    bundle: ReviewBundle,
    lookup: VerifierLookup,
    seen_files: set[str],
    *,
    max_total_chars: int = 4000,
) -> tuple[list[dict[str, str]], set[str]]:
    snippets: list[dict[str, str]] = []
    added_files: set[str] = set()
    used = 0
    for path in lookup.files:
        if path in bundle.context_files and path not in seen_files and used < max_total_chars:
            excerpt = bundle.context_files[path][: max_total_chars - used]
            snippets.append({"file": path, "excerpt": excerpt})
            added_files.add(path)
            used += len(excerpt)
    for symbol in lookup.symbols:
        if not symbol.strip() or used >= max_total_chars:
            continue
        pattern = re.compile(rf"\b{re.escape(symbol.strip())}\b")
        for path, text in sorted(bundle.context_files.items()):
            if path in seen_files or path in added_files or used >= max_total_chars:
                continue
            lines = text.splitlines()
            for idx, line in enumerate(lines):
                if pattern.search(line):
                    start = max(0, idx - 5)
                    end = min(len(lines), idx + 35)
                    excerpt = "\n".join(lines[start:end])[: max_total_chars - used]
                    snippets.append(
                        {
                            "file": path,
                            "symbol": symbol,
                            "lines": f"{start + 1}-{end}",
                            "excerpt": excerpt,
                        }
                    )
                    added_files.add(path)
                    used += len(excerpt)
                    break
    return snippets, added_files


async def verify_candidates(
    bundle: ReviewBundle, candidates: list[FinderCandidate], client: VLLMClient
) -> VerificationBatch:
    semaphore = asyncio.Semaphore(client.settings.verifier_concurrency)
    verifier_model = client.settings.verifier_model or None
    max_lookups = client.settings.verifier_max_lookups

    async def verify(candidate: FinderCandidate) -> VerificationBatch:
        async with semaphore:
            try:
                usages: list[InferenceUsage] = []
                extra_context: list[dict[str, str]] = []
                seen_files: set[str] = set()
                output, usage = await client.generate(
                    build_verifier_prompt(bundle, candidate),
                    VerifierOutput,
                    stage="verifier",
                    role=candidate.finding_id,
                    model=verifier_model,
                )
                usages.append(usage)
                if output.finding_id != candidate.finding_id:
                    raise InferenceFailure(
                        InferenceError(
                            stage="verifier",
                            role=candidate.finding_id,
                            code="invalid_output",
                            message="Verifier returned a mismatched candidate ID",
                        )
                    )
                for _ in range(max_lookups):
                    if output.verdict != "uncertain" or not bundle.context_files:
                        break
                    if not (set(bundle.context_files) - seen_files):
                        break
                    try:
                        lookup, lookup_usage = await client.generate(
                            build_verifier_lookup_prompt(bundle, candidate, seen_files),
                            VerifierLookup,
                            stage="verifier",
                            role=candidate.finding_id,
                            model=verifier_model,
                        )
                        usages.append(lookup_usage)
                        if not lookup.need_context:
                            break
                        snippets, added_files = _resolve_lookup(bundle, lookup, seen_files)
                        if not snippets:
                            break
                        seen_files.update(added_files)
                        extra_context.extend(snippets)
                        next_output, retry_usage = await client.generate(
                            build_verifier_prompt(bundle, candidate, extra_context=extra_context),
                            VerifierOutput,
                            stage="verifier",
                            role=candidate.finding_id,
                            model=verifier_model,
                        )
                        usages.append(retry_usage)
                        if next_output.finding_id != candidate.finding_id:
                            break
                        output = next_output
                    except InferenceFailure:
                        break
                if output.verdict == "uncertain" and output.calibrated_confidence >= 80:
                    output.calibrated_confidence = 79
                return VerificationBatch(
                    findings=[VerifiedCandidate(candidate=candidate, verification=output)],
                    usage=usages,
                )
            except InferenceFailure as exc:
                # Fail closed while preserving the candidate for later inspection.
                return VerificationBatch(
                    findings=[
                        VerifiedCandidate(
                            candidate=candidate,
                            verification=VerifierOutput(
                                finding_id=candidate.finding_id,
                                verdict="uncertain",
                                calibrated_confidence=0,
                                severity=candidate.severity,
                                refutation_attempt="Verification failed; no confidence assigned.",
                            ),
                        )
                    ],
                    errors=[exc.error],
                )

    batches = await asyncio.gather(*(verify(c) for c in candidates))
    return VerificationBatch(
        findings=[f for b in batches for f in b.findings],
        usage=[u for b in batches for u in b.usage],
        errors=[e for b in batches for e in b.errors],
    )
