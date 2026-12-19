from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CODEMIND_", env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./.codemind-data/codemind.db"
    # Older .env files used an empty string. Accept it here so settings sources
    # can pass it to the validator instead of requiring JSON for every value.
    allowed_local_roots: list[str] | Literal[""] = Field(default_factory=list)
    auth_mode: Literal["local_dev", "oidc"] = "local_dev"
    jwt_hs256_secret: str = ""
    jwt_issuer: str = ""
    jwt_audience: str = ""
    redis_url: str = ""
    worker_poll_interval_seconds: float = Field(default=1.0, ge=0.1, le=60.0)
    worker_inline_fallback: bool = True
    max_repository_files: int = Field(default=20_000, ge=1, le=200_000)
    max_file_bytes: int = Field(default=1_000_000, ge=1024, le=20_000_000)
    max_total_bytes: int = Field(default=50_000_000, ge=1024, le=2_000_000_000)
    github_timeout_seconds: int = Field(default=30, ge=1, le=600)
    github_app_id: str = ""
    github_app_slug: str = "codemind-app"
    github_private_key_pem: str = ""
    github_webhook_secret: str = ""
    github_api_url: str = "https://api.github.com"
    github_allow_simulator: bool = True
    opensearch_url: str = ""
    qdrant_url: str = ""
    ollama_url: str = ""
    embedding_model: str = "embeddinggemma"
    llm_provider: Literal["deterministic", "ollama"] = "deterministic"
    llm_model: str = "qwen2.5-coder:7b"
    llm_timeout_seconds: int = Field(default=30, ge=1, le=300)
    investigation_max_steps: int = Field(default=6, ge=1, le=12)
    retrieval_timeout_seconds: int = Field(default=5, ge=1, le=60)
    neo4j_url: str = ""
    neo4j_database: str = "neo4j"
    neo4j_username: str = "neo4j"
    neo4j_password: str = ""
    sandbox_url: str = ""
    sandbox_token: str = ""
    sandbox_image: str = "codemind-sandbox:latest"
    sandbox_timeout_seconds: int = Field(default=120, ge=1, le=300)

    @field_validator("allowed_local_roots")
    @classmethod
    def normalize_empty_roots(cls, value: list[str] | Literal[""]) -> list[str]:
        return value or []


@lru_cache
def get_settings() -> Settings:
    return Settings()
