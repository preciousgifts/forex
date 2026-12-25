"""Multi-provider async LLM gateway with routing, schema repair, fallbacks, and cost caps."""

import json
import re
import time
from collections.abc import Mapping
from decimal import Decimal
from typing import Any, Protocol, TypeVar

import httpx
import structlog
from pydantic import BaseModel, ValidationError

from forex_core.config_loader import LLMRoutingConfig, ModelSpec
from forex_core.contracts.enums import AgentName, LLMProvider
from forex_core.llm.base import LLMCompletionResult, LLMUsageRecord
from forex_core.settings import Settings

SchemaT = TypeVar("SchemaT", bound=BaseModel)

# Approximate pricing (USD per 1M input/output tokens) for daily cost budgeting.
_PRICE_PER_1M: dict[str, tuple[Decimal, Decimal]] = {
    "gemini-2.5-flash": (Decimal("0.15"), Decimal("0.60")),
    "gemini-2.5-pro": (Decimal("1.25"), Decimal("10.00")),
    "gpt-4o-mini": (Decimal("0.15"), Decimal("0.60")),
    "gpt-4.1": (Decimal("2.00"), Decimal("8.00")),
    "claude-3-5-haiku-latest": (Decimal("0.80"), Decimal("4.00")),
    "claude-sonnet-4-20250514": (Decimal("3.00"), Decimal("15.00")),
}


class LLMBudgetExceededError(RuntimeError):
    """Raised when daily LLM spend reaches the configured cap."""


class LLMGatewayError(RuntimeError):
    """Raised when all providers and retries fail for an agent call."""


class ProviderClient(Protocol):
    """Low-level async completion adapter for a single LLM vendor."""

    async def complete_json(
        self,
        spec: ModelSpec,
        system_prompt: str,
        user_payload: str,
        json_schema: dict[str, Any],
    ) -> LLMCompletionResult: ...


def estimate_cost_usd(model: str, input_tokens: int, output_tokens: int) -> Decimal:
    in_price, out_price = _PRICE_PER_1M.get(model, (Decimal("1.00"), Decimal("4.00")))
    cost = (Decimal(input_tokens) * in_price + Decimal(output_tokens) * out_price) / Decimal(
        "1000000"
    )
    return cost.quantize(Decimal("0.000001"))


def extract_json_object(raw_text: str) -> str:
    """Strip markdown code fences if a provider wrapped JSON in ```json ... ```."""
    stripped = raw_text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)\s*```", stripped, flags=re.DOTALL | re.IGNORECASE)
    if fence:
        return fence.group(1).strip()
    return stripped


class OpenAICompatClient:
    """Async httpx client for OpenAI and OpenAI-compatible chat-completions endpoints."""

    def __init__(self, api_key: str, base_url: str = "https://api.openai.com/v1") -> None:
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")

    async def complete_json(
        self,
        spec: ModelSpec,
        system_prompt: str,
        user_payload: str,
        json_schema: dict[str, Any],
    ) -> LLMCompletionResult:
        t0 = time.monotonic()
        headers = {"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"}
        body: dict[str, Any] = {
            "model": spec.model,
            "temperature": spec.temperature,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "system",
                    "content": f"{system_prompt}\n\nJSON Schema:\n{json.dumps(json_schema)}",
                },
                {"role": "user", "content": user_payload},
            ],
        }
        async with httpx.AsyncClient(timeout=spec.timeout_s) as client:
            resp = await client.post(
                f"{self._base_url}/chat/completions", headers=headers, json=body
            )
            resp.raise_for_status()
            data = resp.json()

        content = str(data["choices"][0]["message"]["content"])
        usage = data.get("usage", {})
        in_tok = int(usage.get("prompt_tokens", 0))
        out_tok = int(usage.get("completion_tokens", 0))
        latency_ms = int((time.monotonic() - t0) * 1000)
        return LLMCompletionResult(
            parsed_json=extract_json_object(content),
            usage=LLMUsageRecord(
                provider=spec.provider,
                model=spec.model,
                input_tokens=in_tok,
                output_tokens=out_tok,
                cost_usd=estimate_cost_usd(spec.model, in_tok, out_tok),
                latency_ms=latency_ms,
            ),
        )


class AnthropicClient:
    """Async httpx client for Anthropic Messages API."""

    def __init__(self, api_key: str) -> None:
        self._api_key = api_key

    async def complete_json(
        self,
        spec: ModelSpec,
        system_prompt: str,
        user_payload: str,
        json_schema: dict[str, Any],
    ) -> LLMCompletionResult:
        t0 = time.monotonic()
        headers = {
            "x-api-key": self._api_key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
        body: dict[str, Any] = {
            "model": spec.model,
            "max_tokens": 2048,
            "temperature": spec.temperature,
            "system": (
                f"{system_prompt}\n\nReturn ONLY a valid JSON object matching:\n"
                f"{json.dumps(json_schema)}"
            ),
            "messages": [{"role": "user", "content": user_payload}],
        }
        async with httpx.AsyncClient(timeout=spec.timeout_s) as client:
            resp = await client.post(
                "https://api.anthropic.com/v1/messages", headers=headers, json=body
            )
            resp.raise_for_status()
            data = resp.json()

        content = str(data["content"][0]["text"])
        usage = data.get("usage", {})
        in_tok = int(usage.get("input_tokens", 0))
        out_tok = int(usage.get("output_tokens", 0))
        latency_ms = int((time.monotonic() - t0) * 1000)
        return LLMCompletionResult(
            parsed_json=extract_json_object(content),
            usage=LLMUsageRecord(
                provider=spec.provider,
                model=spec.model,
                input_tokens=in_tok,
                output_tokens=out_tok,
                cost_usd=estimate_cost_usd(spec.model, in_tok, out_tok),
                latency_ms=latency_ms,
            ),
        )


class GeminiClient:
    """Async httpx client for Google Gemini generateContent REST API."""

    def __init__(self, api_key: str) -> None:
        self._api_key = api_key

    async def complete_json(
        self,
        spec: ModelSpec,
        system_prompt: str,
        user_payload: str,
        json_schema: dict[str, Any],
    ) -> LLMCompletionResult:
        t0 = time.monotonic()
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{spec.model}:generateContent?key={self._api_key}"
        )
        body: dict[str, Any] = {
            "system_instruction": {
                "parts": [
                    {
                        "text": (
                            f"{system_prompt}\n\nReturn ONLY JSON matching schema:\n"
                            f"{json.dumps(json_schema)}"
                        )
                    }
                ]
            },
            "contents": [{"parts": [{"text": user_payload}]}],
            "generationConfig": {
                "temperature": spec.temperature,
                "responseMimeType": "application/json",
            },
        }
        async with httpx.AsyncClient(timeout=spec.timeout_s) as client:
            resp = await client.post(url, json=body)
            resp.raise_for_status()
            data = resp.json()

        content = str(data["candidates"][0]["content"]["parts"][0]["text"])
        meta = data.get("usageMetadata", {})
        in_tok = int(meta.get("promptTokenCount", 0))
        out_tok = int(meta.get("candidatesTokenCount", 0))
        latency_ms = int((time.monotonic() - t0) * 1000)
        return LLMCompletionResult(
            parsed_json=extract_json_object(content),
            usage=LLMUsageRecord(
                provider=spec.provider,
                model=spec.model,
                input_tokens=in_tok,
                output_tokens=out_tok,
                cost_usd=estimate_cost_usd(spec.model, in_tok, out_tok),
                latency_ms=latency_ms,
            ),
        )


def build_configured_clients(settings: Settings) -> dict[LLMProvider, ProviderClient]:
    """Instantiate clients only for providers whose API keys are configured."""
    clients: dict[LLMProvider, ProviderClient] = {}
    if settings.gemini_api_key:
        clients[LLMProvider.GEMINI] = GeminiClient(settings.gemini_api_key)
    if settings.openai_api_key:
        clients[LLMProvider.OPENAI] = OpenAICompatClient(settings.openai_api_key)
    if settings.anthropic_api_key:
        clients[LLMProvider.ANTHROPIC] = AnthropicClient(settings.anthropic_api_key)
    if settings.openai_compat_base_url:
        clients[LLMProvider.OPENAI_COMPAT] = OpenAICompatClient(
            api_key=settings.openai_compat_api_key,
            base_url=settings.openai_compat_base_url,
        )
    return clients


class MultiProviderLLMGateway:
    """Routes structured agent requests across vendors with repair retries, fallbacks, & caps."""

    def __init__(
        self,
        routing_config: LLMRoutingConfig,
        clients: Mapping[LLMProvider, ProviderClient],
    ) -> None:
        self._routing = routing_config
        self._clients = dict(clients)
        self._daily_cost_usd = Decimal("0")
        self._log = structlog.get_logger("llm-gateway")

    @property
    def daily_cost_usd(self) -> Decimal:
        return self._daily_cost_usd

    def reset_daily_cost(self) -> None:
        self._daily_cost_usd = Decimal("0")

    async def generate_structured(
        self,
        agent: AgentName,
        system_prompt: str,
        user_payload: str,
        response_model: type[SchemaT],
    ) -> tuple[SchemaT, LLMUsageRecord]:
        if self._daily_cost_usd >= self._routing.max_daily_cost_usd:
            raise LLMBudgetExceededError(
                f"Daily LLM spend ${self._daily_cost_usd} reached cap "
                f"${self._routing.max_daily_cost_usd}"
            )

        route = self._routing.routes[agent]
        candidates = [route.primary, *route.fallbacks]
        schema = response_model.model_json_schema()
        errors: list[str] = []

        for spec in candidates:
            client = self._clients.get(spec.provider)
            if client is None:
                errors.append(f"{spec.provider.value}:not_configured")
                continue

            prompt_payload = user_payload
            for attempt in range(self._routing.max_schema_repair_retries + 1):
                try:
                    result = await client.complete_json(spec, system_prompt, prompt_payload, schema)
                    self._daily_cost_usd += result.usage.cost_usd
                    cleaned = extract_json_object(result.parsed_json)
                    parsed = response_model.model_validate_json(cleaned)
                    return parsed, result.usage
                except ValidationError as exc:
                    err_msg = (
                        f"{spec.provider.value}/{spec.model} schema_error: {exc.error_count()}"
                    )
                    errors.append(err_msg)
                    if attempt < self._routing.max_schema_repair_retries:
                        prompt_payload = (
                            f"{user_payload}\n\n"
                            f"Previous JSON failed validation. Fix these errors and return ONLY "
                            f"valid JSON:\n{exc}"
                        )
                        continue
                    self._log.warning(
                        "llm_schema_exhausted",
                        agent=agent.value,
                        provider=spec.provider.value,
                        model=spec.model,
                    )
                except Exception as exc:
                    errors.append(f"{spec.provider.value}/{spec.model} error: {exc}")
                    self._log.warning(
                        "llm_provider_failed",
                        agent=agent.value,
                        provider=spec.provider.value,
                        model=spec.model,
                        error=str(exc),
                    )
                    break

        raise LLMGatewayError(f"All LLM candidates failed for {agent.value}: {'; '.join(errors)}")
