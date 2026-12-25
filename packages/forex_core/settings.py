"""Environment-driven application settings shared across microservices."""

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from forex_core.contracts.enums import AutonomyMode, BrokerType


class Settings(BaseSettings):
    """Base settings loaded from environment variables or `.env`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: str = "development"
    autonomy_mode: AutonomyMode = AutonomyMode.PAPER_AUTO
    log_level: str = "INFO"
    default_account_id: str = "paper_main"
    config_dir: Path = Path("configs")
    display_timezone: str = "Africa/Lagos"

    database_url: str = Field(
        default="postgresql+asyncpg://forex:change_me_local_only@localhost:5432/forex_agents"
    )
    redis_url: str = "redis://localhost:6379/0"

    api_host: str = "0.0.0.0"
    api_port: int = 8000
    jwt_secret: str = "dev-insecure-change-me"
    jwt_access_ttl_min: int = 60
    cors_origins: str = "http://localhost:5173"

    active_broker: BrokerType = BrokerType.PAPER

    # LLM provider credentials (optional until Phase 3)
    gemini_api_key: str = ""
    openai_api_key: str = ""
    anthropic_api_key: str = ""
    openai_compat_base_url: str = ""
    openai_compat_api_key: str = ""

    # Telegram bot settings (optional until Phase 4)
    telegram_bot_token: str = ""
    telegram_allowed_chat_ids: str = ""

    @property
    def cors_origin_list(self) -> list[str]:
        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]
