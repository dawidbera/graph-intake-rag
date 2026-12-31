"""Application settings loaded from environment variables with safe local defaults."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration for database, Graph API, IMAP, RAG, and webhooks."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = "local"
    log_level: str = "INFO"

    database_url: str = "postgresql+asyncpg://graphintake:graphintake@localhost:5432/graphintake"
    sync_database_url: str = (
        "postgresql+psycopg://graphintake:graphintake@localhost:5432/graphintake"
    )

    graph_base_url: str = "http://localhost:8090/v1.0"
    graph_authority_url: str = "http://localhost:8090"
    graph_tenant_id: str = "00000000-0000-0000-0000-000000000001"
    graph_client_id: str = "local-mock-client-id"
    graph_client_secret: str = "local-mock-client-secret"
    graph_use_mock_token: bool = True

    imap_host: str = "localhost"
    imap_port: int = 1143
    imap_use_ssl: bool = False
    smtp_host: str = "localhost"
    smtp_port: int = 1025

    llm_provider: Literal["mock", "openai", "anthropic"] = "mock"
    embedding_provider: Literal["mock", "openai"] = "mock"
    openai_api_key: str = ""
    anthropic_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    anthropic_model: str = "claude-3-5-sonnet-latest"
    embedding_dim: int = 384

    outbound_webhook_url: str = ""
    outbound_webhook_secret: str = "local-dev-hmac-secret"
    otel_service_name: str = "graph-intake-rag"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached settings singleton so request handlers reuse parsed config."""
    return Settings()
