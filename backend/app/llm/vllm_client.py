"""Small HTTP-only client for vLLM's OpenAI-compatible API."""

import asyncio
import json
import random
import time
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ValidationError

from app.config import Settings
from app.schemas import InferenceError, InferenceUsage


class InferenceFailure(Exception):
    def __init__(self, error: InferenceError) -> None:
        super().__init__(error.message)
        self.error = error


class VLLMClient:
    def __init__(self, settings: Settings, client: httpx.AsyncClient) -> None:
        self.settings = settings
        self.client = client

    async def generate[T: BaseModel](
        self,
        prompt: str,
        schema: type[T],
        *,
        stage: Literal["finder", "verifier"],
        role: str,
        model: str | None = None,
    ) -> tuple[T, InferenceUsage]:
        def fail(code: Any, message: str) -> InferenceFailure:
            return InferenceFailure(
                InferenceError(stage=stage, role=role, code=code, message=message)
            )

        max_chars = min(
            self.settings.prompt_max_chars,
            max(1000, (self.settings.vllm_max_model_len - self.settings.vllm_max_tokens) * 3),
        )
        if len(prompt) > max_chars:
            raise fail("budget", "Review exceeds the configured prompt budget")
        default_stage_model = (
            ("finder-lora" if stage == "finder" else "verifier-lora")
            if self.settings.lora_enabled
            else self.settings.vllm_model
        )
        target_model = model or default_stage_model
        payload: dict[str, Any] = {
            "model": target_model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0,
            "max_tokens": self.settings.vllm_max_tokens,
        }
        if self.settings.vllm_disable_thinking:
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        if self.settings.vllm_schema_mode == "guided_json":
            payload["guided_json"] = schema.model_json_schema()
        elif self.settings.vllm_schema_mode == "structured_outputs":
            payload["structured_outputs"] = {"json": schema.model_json_schema()}
        else:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": schema.__name__,
                    "strict": True,
                    "schema": schema.model_json_schema(),
                },
            }
        headers = {}
        if key := self.settings.vllm_api_key.get_secret_value():
            headers["Authorization"] = f"Bearer {key}"
        start = time.perf_counter()
        url = self.settings.vllm_base_url.rstrip("/") + "/chat/completions"
        response = await self._post_with_retries(url, payload, headers, schema, fail)
        try:
            data = response.json()
            choice = data["choices"][0]
            if choice.get("finish_reason") != "stop":
                raise ValueError("Incomplete generation")
            result = schema.model_validate_json(choice["message"]["content"])
            usage = data.get("usage") or {}
            details = usage.get("prompt_tokens_details") or {}
            observed = InferenceUsage(
                prompt_tokens=usage.get("prompt_tokens", 0),
                cached_tokens=details.get("cached_tokens"),
                latency_ms=(time.perf_counter() - start) * 1000,
            )
            return result, observed
        except (
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            AttributeError,
            ValidationError,
        ) as exc:
            raise fail(
                "invalid_output", "Inference returned incomplete or invalid schema JSON"
            ) from exc

    async def _post_with_retries(
        self,
        url: str,
        payload: dict[str, Any],
        headers: dict[str, str],
        schema: type[BaseModel],
        fail: Any,
    ) -> httpx.Response:
        retryable = {429, 502, 503, 504}
        fallback_used = False
        max_attempts = 1 + self.settings.vllm_max_retries
        for attempt in range(max_attempts):
            try:
                response = await self.client.post(
                    url,
                    json=payload,
                    headers=headers,
                    timeout=self.settings.vllm_timeout_seconds,
                )
            except httpx.TimeoutException as exc:
                if attempt + 1 >= max_attempts:
                    raise fail("timeout", "Inference request timed out") from exc
                await self._backoff(attempt)
                continue
            except httpx.TransportError as exc:
                if attempt + 1 >= max_attempts:
                    raise fail("http", "Inference endpoint request failed") from exc
                await self._backoff(attempt)
                continue
            if (
                response.status_code in {400, 422}
                and not fallback_used
                and self.settings.vllm_json_fallback
                and self.settings.vllm_schema_mode == "response_format"
            ):
                fallback_used = True
                schema_hint = json.dumps(schema.model_json_schema(), sort_keys=True)
                payload = {
                    **payload,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {
                            "role": "user",
                            "content": payload["messages"][0]["content"]
                            + f"\nReturn only JSON matching this schema:\n{schema_hint}",
                        }
                    ],
                }
                continue
            if response.status_code in retryable and attempt + 1 < max_attempts:
                await self._backoff(attempt, response.headers.get("retry-after"))
                continue
            try:
                response.raise_for_status()
            except httpx.HTTPError as exc:
                raise fail("http", "Inference endpoint request failed") from exc
            return response
        raise fail("http", "Inference endpoint request failed")

    async def _backoff(self, attempt: int, retry_after: str | None = None) -> None:
        delay = self.settings.vllm_retry_base_seconds * (2**attempt)
        if retry_after is not None:
            try:
                delay = max(delay, min(30.0, float(retry_after)))
            except ValueError:
                pass
        if delay > 0:
            await asyncio.sleep(min(30.0, delay + random.uniform(0.0, 0.25 * delay)))
