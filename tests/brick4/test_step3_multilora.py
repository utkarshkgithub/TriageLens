"""Brick 4 Step 3 tests: multi-LoRA routing, dynamic fallback, and lora_8b profile."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime

import httpx
import pytest
from app.agents.orchestrator import ReviewOrchestrator
from app.config import Settings
from app.llm.vllm_client import VLLMClient
from app.pipeline.stage0 import Stage0
from app.schemas import (
    FinderOutput,
    PRContext,
    PRSource,
    ReviewResult,
    StoredReview,
    VerifierOutput,
)
from app.storage.db import SCHEMA


def test_vllm_client_hot_swaps_between_multilora_and_base() -> None:
    observed_models: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        observed_models.append(body["model"])
        if len(observed_models) in (1, 3):
            content = FinderOutput(findings=[]).model_dump_json()
        else:
            content = VerifierOutput(
                finding_id="f-1",
                verdict="refuted",
                refutation_attempt="Bounded check prevents defect.",
                calibrated_confidence=15,
                severity="important",
                pre_existing=False,
            ).model_dump_json()
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": content}}],
                "usage": {"prompt_tokens": 120, "prompt_tokens_details": {"cached_tokens": 80}},
            },
        )

    async def run_check() -> None:
        settings = Settings(_env_file=None, lora_enabled=True, vllm_model="Qwen/Qwen2.5-Coder-7B-Instruct")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = VLLMClient(settings, http)
            await client.generate("prompt-stage1", FinderOutput, stage="finder", role="A")
            await client.generate("prompt-stage2", VerifierOutput, stage="verifier", role="verifier")
            # Dynamic fallback on the same server/client without restart.
            settings.lora_enabled = False
            await client.generate("prompt-base1", FinderOutput, stage="finder", role="A")
            await client.generate("prompt-base2", VerifierOutput, stage="verifier", role="verifier")

    import asyncio

    asyncio.run(run_check())
    assert observed_models == [
        "finder-lora",
        "verifier-lora",
        "Qwen/Qwen2.5-Coder-7B-Instruct",
        "Qwen/Qwen2.5-Coder-7B-Instruct",
    ]


def test_orchestrator_toggle_and_lora_8b_storage_contract() -> None:
    sent_models: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        sent_models.append(body["model"])
        if body["model"] in ("finder-lora", "Qwen/Qwen2.5-Coder-7B-Instruct") and len(sent_models) % 2 == 1:
            content = json.dumps(
                {
                    "findings": [
                        {
                            "file": "app.py",
                            "line_start": 2,
                            "line_end": 2,
                            "finding_id": "f-1",
                            "source_agent": "A",
                            "category": "security",
                            "cwe_id": "CWE-94",
                            "severity": "important",
                            "confidence": 90,
                            "reasoning": "eval on user input",
                            "suggested_patch": "Avoid eval",
                        }
                    ]
                }
            )
        else:
            content = VerifierOutput(
                finding_id="f-1",
                verdict="confirmed",
                refutation_attempt="No validation present.",
                calibrated_confidence=91,
                severity="important",
                pre_existing=False,
            ).model_dump_json()
        return httpx.Response(
            200,
            json={"choices": [{"finish_reason": "stop", "message": {"content": content}}], "usage": {"prompt_tokens": 50}},
        )

    source = PRSource(
        context=PRContext(
            delivery_id="multilora-toggle-1",
            action="opened",
            repo_full_name="org/repo",
            pr_number=7,
            base_sha="a" * 40,
            head_sha="b" * 40,
        ),
        diff="diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n@@ -1 +1,2 @@\n def run(x):\n+    return eval(x)\n",
        files={"app.py": "def run(x):\n    return eval(x)\n"},
    )

    async def exercise() -> ReviewResult:
        settings = Settings(_env_file=None, lora_enabled=True, vllm_model="Qwen/Qwen2.5-Coder-7B-Instruct")
        stage0 = Stage0(settings)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            orch = ReviewOrchestrator(stage0, VLLMClient(settings, http))
            res_lora = await orch.run(source)
            settings.lora_enabled = False
            await orch.run(source)
            return res_lora

    import asyncio

    result = asyncio.run(exercise())
    assert sent_models == [
        "finder-lora",
        "verifier-lora",
        "Qwen/Qwen2.5-Coder-7B-Instruct",
        "Qwen/Qwen2.5-Coder-7B-Instruct",
    ]
    assert "'lora_8b'" in SCHEMA
    stored = StoredReview(id="rev-lora-1", created_at=datetime.now(UTC), model_profile="lora_8b", result=result)
    assert stored.model_profile == "lora_8b"


@pytest.mark.skipif(not os.environ.get("RUN_LIVE_MODAL_TESTS"), reason="Set RUN_LIVE_MODAL_TESTS=1 to hit Modal vLLM")
def test_live_modal_multilora_and_base_fallback() -> None:
    import asyncio

    settings = Settings(_env_file="backend/.env", lora_enabled=True)
    headers = {"Authorization": f"Bearer {settings.vllm_api_key.get_secret_value()}"}

    async def live_probe() -> tuple[set[str], list[dict]]:
        calls: list[dict] = []

        async with httpx.AsyncClient(timeout=180.0, follow_redirects=True) as http:
            models_resp = await http.get(settings.vllm_base_url.rstrip("/") + "/models", headers=headers)
            models_resp.raise_for_status()
            ids = {m["id"] for m in models_resp.json()["data"]}
            client = VLLMClient(settings, http)
            f1, u1 = await client.generate("Return empty findings JSON.", FinderOutput, stage="finder", role="A")
            calls.append({"stage": "finder_lora", "findings": len(f1.findings), "tokens": u1.prompt_tokens})
            settings.lora_enabled = False
            f2, u2 = await client.generate("Return empty findings JSON.", FinderOutput, stage="finder", role="A")
            calls.append({"stage": "finder_base", "findings": len(f2.findings), "tokens": u2.prompt_tokens})
            return ids, calls

    served_ids, probes = asyncio.run(live_probe())
    assert {"Qwen/Qwen2.5-Coder-7B-Instruct", "finder-lora", "verifier-lora"}.issubset(served_ids)
    assert len(probes) == 2
