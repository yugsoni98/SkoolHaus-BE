"""Application settings, read once from the environment."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Env = Literal["local", "test", "staging", "production"]
_PLACEHOLDER_MARKERS = ("change", "local-dev", "placeholder", "secret-key")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: Env = "local"
    database_url: str = "postgresql+asyncpg://classhive_app:classhive_app@localhost:5432/classhive"
    database_migration_url: str = (
        "postgresql+psycopg://classhive_owner:classhive_owner@localhost:5432/classhive"
    )
    db_pool_size: int = 10
    db_max_overflow: int = 5
    redis_url: str = "redis://localhost:6379/0"
    celery_broker_url: str = "redis://localhost:6379/1"
    secret_key: str = Field(default="local-dev-only-secret-key-change-me-0000000000000000")
    cors_origins: list[str] = ["http://localhost:5173"]
    cors_allow_credentials: bool = True
    log_level: str = "INFO"
    log_json: bool = False
    otel_enabled: bool = False
    otel_exporter_otlp_endpoint: str = ""
    sentry_dsn: str = ""
    enabled_modules: list[str] = ["system", "platform", "identity"]
    dev_tenant_header: bool = False
    celery_eager: bool = False

    @property
    def is_deployed(self) -> bool:
        return self.app_env in ("staging", "production")

    @model_validator(mode="after")
    def _check_safety(self) -> "Settings":
        if self.cors_allow_credentials and "*" in self.cors_origins:
            raise ValueError("CORS_ORIGINS may not contain '*' while credentials are allowed")
        if self.is_deployed:
            if len(self.secret_key) < 32 or any(
                m in self.secret_key.lower() for m in _PLACEHOLDER_MARKERS
            ):
                raise ValueError("SECRET_KEY must be a real secret of at least 32 characters")
            if self.dev_tenant_header:
                raise ValueError("DEV_TENANT_HEADER may only be on in local or test")
            if not self.log_json:
                self.log_json = True
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
