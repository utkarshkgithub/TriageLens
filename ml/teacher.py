"""Oracle-grounded async prose synthesis and optional teacher refinement for LoRA datasets."""

from __future__ import annotations

import asyncio
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from app.config import Settings
from app.schemas import FinderOutput, VerifierOutput

ORACLE_CACHE_PATH = Path("ml/cache/oracle_prose_cache.json")


@dataclass(slots=True)
class TeacherConfig:
    url: str
    model: str
    api_key: str


def detect_teacher_config(
    *,
    url: str | None = None,
    model: str | None = None,
    api_key_env: str | None = None,
) -> TeacherConfig | None:
    candidates = [api_key_env] if api_key_env else []
    candidates.extend(["TEACHER_API_KEY", "NVIDIA_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY"])
    for env_name in candidates:
        if not env_name:
            continue
        key = os.environ.get(env_name, "").strip()
        if not key:
            continue
        if env_name == "GEMINI_API_KEY":
            default_url = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
            default_model = "gemini-2.5-flash"
        elif env_name == "NVIDIA_API_KEY":
            default_url = "https://integrate.api.nvidia.com/v1/chat/completions"
            default_model = "qwen/qwen2.5-coder-32b-instruct"
        else:
            default_url = "https://api.openai.com/v1/chat/completions"
            default_model = "gpt-4o-mini"
        return TeacherConfig(
            url=(url or os.environ.get("TEACHER_BASE_URL") or default_url).rstrip("/"),
            model=model or os.environ.get("TEACHER_MODEL") or default_model,
            api_key=key,
        )
    return None


def strip_cve_trivia(text: str) -> str:
    """Remove product version strings and CVE identifiers so models learn code patterns, not trivia."""
    cleaned = re.sub(r"CVE-\d{4}-\d{4,}", "", text, flags=re.IGNORECASE)
    cleaned = re.sub(
        r"\b(?:before|prior to|through|up to)\s+\d+(?:\.\d+)+(?:-[A-Za-z0-9.]+)?",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"[\x00-\x1f\t\r\n]+", " ", cleaned)
    cleaned = cleaned.replace("\\", "/").replace('"', "'")
    return re.sub(r"\s{2,}", " ", cleaned).strip(" ,;")


def is_valid_verifier_prose(verdict: str, text: str) -> bool:
    """Reject contradictory verifier explanations (e.g. 'claim is incorrect' inside 'confirmed')."""
    lower = text.lower()
    if verdict == "confirmed":
        denial_markers = (
            "incorrect",
            "false positive",
            "does not contain",
            "does not exhibit",
            "does not have",
            "not vulnerable",
            "no vulnerability",
            "no security issue",
            "no issue",
            "is safe",
            "already handles",
            "already checks",
            "already validates",
            "properly validates",
            "properly handles",
            "no flaw",
            "fix does not address",
            "already guarded",
        )
        return not any(marker in lower for marker in denial_markers)
    if verdict == "refuted":
        if "claim is correct" in lower:
            return False
        if "is vulnerable" in lower and not any(
            guard in lower for guard in ("not vulnerable", "incorrect", "safe", "disprov")
        ):
            return False
    return True


def _sanitize_short(text: Any, max_len: int) -> str:
    raw = strip_cve_trivia(str(text or ""))
    if len(raw) > max_len:
        cut = raw[:max_len].rsplit(" ", 1)[0]
        raw = (cut or raw[:max_len]).rstrip(" ,;")
    return raw


async def _synthesize_one_oracle(
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    endpoint: str,
    headers: dict[str, str],
    model: str,
    job: dict[str, Any],
) -> tuple[str, dict[str, str] | None]:
    prompt = job["oracle_prompt"]
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.15,
        "max_tokens": 220,
        "response_format": {"type": "json_object"},
    }
    async with sem:
        for attempt in range(3):
            try:
                resp = await client.post(endpoint, headers=headers, json=payload, timeout=90.0)
                if resp.status_code in {429, 502, 503, 504} and attempt < 2:
                    await asyncio.sleep(1.5 * (attempt + 1))
                    continue
                resp.raise_for_status()
                data = resp.json()
                choice = data["choices"][0]
                if choice.get("finish_reason") != "stop":
                    return job["cache_key"], None
                parsed = json.loads(choice["message"]["content"])
                if not isinstance(parsed, dict):
                    return job["cache_key"], None
                if job["kind"] == "finder":
                    r = _sanitize_short(parsed.get("reasoning"), 300)
                    p = _sanitize_short(parsed.get("suggested_patch"), 170)
                    if len(r) >= 24:
                        return job["cache_key"], {"reasoning": r, "suggested_patch": p}
                else:
                    ref = _sanitize_short(
                        parsed.get("refutation_attempt") or parsed.get("explanation"), 300
                    )
                    verdict = str(job.get("verdict") or "")
                    if len(ref) >= 24 and (not verdict or is_valid_verifier_prose(verdict, ref)):
                        return job["cache_key"], {"refutation_attempt": ref}
                return job["cache_key"], None
            except Exception:
                if attempt < 2:
                    await asyncio.sleep(1.0 * (attempt + 1))
                else:
                    return job["cache_key"], None
    return job["cache_key"], None


async def _run_oracle_batches(
    pending: list[dict[str, Any]],
    *,
    base_url: str,
    api_key: str,
    model: str,
    concurrency: int,
    cache: dict[str, dict[str, str]],
    cache_path: Path,
) -> dict[str, dict[str, str]]:
    endpoint = base_url.rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    sem = asyncio.Semaphore(max(1, concurrency))

    async with httpx.AsyncClient(timeout=300.0, follow_redirects=True) as client:
        models_resp = await client.get(base_url.rstrip("/") + "/models", headers=headers)
        models_resp.raise_for_status()

        for offset in range(0, len(pending), 100):
            chunk = pending[offset : offset + 100]
            results = await asyncio.gather(
                *[
                    _synthesize_one_oracle(client, sem, endpoint, headers, model, j)
                    for j in chunk
                ]
            )
            for ck, val in results:
                if val is not None:
                    cache[ck] = val
            await asyncio.to_thread(cache_path.parent.mkdir, parents=True, exist_ok=True)
            await asyncio.to_thread(
                cache_path.write_text, json.dumps(cache, ensure_ascii=False), encoding="utf-8"
            )
            print(
                f"Oracle cache progress: {min(offset + len(chunk), len(pending))}/{len(pending)} cached_total={len(cache)}",
                flush=True,
            )
    return cache


def populate_oracle_cache(
    jobs: list[dict[str, Any]],
    *,
    cache_path: Path = ORACLE_CACHE_PATH,
    backend_env: Path = Path("backend/.env"),
    concurrency: int = 16,
) -> dict[str, dict[str, str]]:
    """Call Modal base Qwen2.5-Coder-7B-Instruct with oracle labels to write grounded prose."""
    cache: dict[str, dict[str, str]] = {}
    if cache_path.exists():
        cache = json.loads(cache_path.read_text(encoding="utf-8"))

    pending = [j for j in jobs if j["cache_key"] not in cache]
    if not pending:
        return cache

    settings = Settings(_env_file=backend_env if backend_env.exists() else None, lora_enabled=False)
    return asyncio.run(
        _run_oracle_batches(
            pending,
            base_url=settings.vllm_base_url,
            api_key=settings.vllm_api_key.get_secret_value(),
            model=settings.vllm_model,
            concurrency=concurrency,
            cache=cache,
            cache_path=cache_path,
        )
    )


def refine_row_with_teacher(
    client: httpx.Client,
    cfg: TeacherConfig,
    row: dict[str, Any],
) -> dict[str, Any]:
    """Ask an external teacher to refine prose fields while locking oracle labels."""
    user_prompt = row["messages"][0]["content"]
    oracle_json = row["messages"][1]["content"]
    task = row["task"]
    instruction = (
        "Rewrite ONLY the explanatory prose fields (`reasoning`, `suggested_patch` or "
        "`refutation_attempt`) inside the Oracle JSON to be concise and grounded in the exact code. "
        "Keep every structural decision (`file`, `line_start`, `line_end`, `cwe_id`, `findings`, "
        "`verdict`, `calibrated_confidence`, `finding_id`) IDENTICAL to Oracle JSON. Return valid JSON only.\n\n"
        f"Review Input:\n{user_prompt[:8000]}\n\nOracle JSON:\n{oracle_json}"
    )
    endpoint = cfg.url if cfg.url.endswith("/chat/completions") else cfg.url + "/chat/completions"
    try:
        resp = client.post(
            endpoint,
            headers={"Authorization": f"Bearer {cfg.api_key}"},
            json={
                "model": cfg.model,
                "messages": [{"role": "user", "content": instruction}],
                "temperature": 0.2,
                "response_format": {"type": "json_object"},
            },
            timeout=30.0,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        if task == "finder":
            orig = FinderOutput.model_validate_json(oracle_json)
            cand = FinderOutput.model_validate_json(content)
            if len(orig.findings) != len(cand.findings):
                return row
            for o, c in zip(orig.findings, cand.findings, strict=True):
                if o.cwe_id != c.cwe_id or o.file != c.file or o.source_agent != c.source_agent:
                    return row
            refined = cand.model_dump_json()
        else:
            orig_v = VerifierOutput.model_validate_json(oracle_json)
            cand_v = VerifierOutput.model_validate_json(content)
            if (
                orig_v.verdict != cand_v.verdict
                or orig_v.finding_id != cand_v.finding_id
                or abs(orig_v.calibrated_confidence - cand_v.calibrated_confidence) > 8
            ):
                return row
            refined = cand_v.model_dump_json()
        return {**row, "messages": [row["messages"][0], {"role": "assistant", "content": refined}]}
    except Exception:
        return row
