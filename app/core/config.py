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
    enabled_modules: list[str] = [
        "system",
        "platform",
        "identity",
        "access",
        "audit",
        "platform_ops",
        "academic",
        "people",
        "admissions",
        "fees",
        "attendance",
        "comms",
        "home",
        "timetable",
        "exams",
    ]
    celery_eager: bool = False
    # Identity (B1)
    argon2_time_cost: int = 3
    argon2_memory_kib: int = 65536
    argon2_parallelism: int = 2
    otp_sender: Literal["fake", "disabled"] = "fake"
    otp_ttl_seconds: int = 300
    jwt_private_key_pem: str = ""
    jwt_previous_public_keys_pem: list[str] = []
    jwt_key_file: str = ".keys/jwt_ed25519.pem"
    jwt_issuer: str = "skoolhaus"
    operator_token_minutes: int = 30
    platform_ops_ip_allowlist: list[str] = []  # CIDRs; required in production
    access_token_minutes: int = 15
    totp_encryption_key: str = ""
    # People (B3)
    identity_encryption_key: str = ""  # Aadhaar and other government numbers
    files_dir: str = ".files"  # local object storage in development
    files_max_bytes: int = 5 * 1024 * 1024
    file_link_seconds: int = 300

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
            if not self.jwt_private_key_pem:
                raise ValueError("JWT_PRIVATE_KEY_PEM must be set outside local and test")
            if self.otp_sender == "fake":
                raise ValueError("the fake OTP sender may only be used in local or test")
            if not self.log_json:
                self.log_json = True
        if self.app_env == "production" and not self.platform_ops_ip_allowlist:
            raise ValueError("PLATFORM_OPS_IP_ALLOWLIST must list the support office networks")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
