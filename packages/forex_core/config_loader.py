"""YAML configuration loaders with strict Pydantic validation."""

from decimal import Decimal
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from forex_core.contracts.enums import AgentName, LLMProvider
from forex_core.contracts.market import PairsConfig
from forex_core.contracts.risk_config import RiskConfig


class ModelSpec(BaseModel):
    model_config = ConfigDict(frozen=True)

    provider: LLMProvider
    model: str
    timeout_s: int = Field(default=30, ge=5, le=300)
    temperature: float = Field(default=0.1, ge=0.0, le=2.0)


class AgentRoute(BaseModel):
    model_config = ConfigDict(frozen=True)

    primary: ModelSpec
    fallbacks: list[ModelSpec] = Field(default_factory=list)


class LLMRoutingConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    version: str = "v1.0.0"
    max_schema_repair_retries: int = Field(default=1, ge=0, le=3)
    max_daily_cost_usd: Decimal = Field(default=Decimal("10.00"), gt=0)
    routes: dict[AgentName, AgentRoute]


def _load_yaml(path: Path) -> dict[str, object]:
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"Expected mapping in YAML config: {path}")
    return data


def load_pairs_config(config_dir: Path) -> PairsConfig:
    return PairsConfig.model_validate(_load_yaml(config_dir / "pairs.yaml"))


def load_risk_config(config_dir: Path) -> RiskConfig:
    return RiskConfig.model_validate(_load_yaml(config_dir / "default_risk.yaml"))


def load_llm_routing_config(config_dir: Path) -> LLMRoutingConfig:
    return LLMRoutingConfig.model_validate(_load_yaml(config_dir / "default_llm_routing.yaml"))
