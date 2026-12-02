from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CODEMIND_", env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./.codemind-data/codemind.db"
    allowed_local_roots: list[str] = Field(default_factory=list)
    max_repository_files: int = Field(default=20_000, ge=1, le=200_000)
    max_file_bytes: int = Field(default=1_000_000, ge=1024, le=20_000_000)
    max_total_bytes: int = Field(default=50_000_000, ge=1024, le=2_000_000_000)
    github_timeout_seconds: int = Field(default=30, ge=1, le=600)


@lru_cache
def get_settings() -> Settings:
    return Settings()
