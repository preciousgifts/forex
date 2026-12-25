"""Multi-provider LLM gateway contracts (implemented with live clients in Phase 3)."""

from decimal import Decimal
from typing import Protocol, TypeVar

from pydantic import BaseModel, ConfigDict

from forex_core.contracts.enums import AgentName, LLMProvider

SchemaT = TypeVar("SchemaT", bound=BaseModel)


class LLMUsageRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    provider: LLMProvider
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal
    latency_ms: int


class LLMCompletionResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    parsed_json: str
    usage: LLMUsageRecord


class LLMGateway(Protocol):
    """Provider-agnostic structured generation contract with routing & fallback."""

    async def generate_structured(
        self,
        agent: AgentName,
        system_prompt: str,
        user_payload: str,
        response_model: type[SchemaT],
    ) -> tuple[SchemaT, LLMUsageRecord]: ...
