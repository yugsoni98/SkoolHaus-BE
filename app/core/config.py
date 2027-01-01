"""Application settings, read once from the environment."""

import hashlib
import json
from functools import lru_cache
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Env = Literal["local", "test", "staging", "production"]
_PLACEHOLDER_MARKERS = ("change", "local-dev", "placeholder", "secret-key")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: Env = "local"
    database_url: str = "postgresql+asyncpg://skoolhaus_app:skoolhaus_app@localhost:5432/skoolhaus"
    database_migration_url: str = (
        "postgresql+psycopg://skoolhaus_owner:skoolhaus_owner@localhost:5432/skoolhaus"
    )
    db_pool_size: int = 10
    db_max_overflow: int = 5
    redis_url: str = "redis://localhost:6379/0"
    celery_broker_url: str = "redis://localhost:6379/1"
    secret_key: str = Field(default="local-dev-only-secret-key-change-me-0000000000000000")
    # The proxies (nginx, a load balancer) whose X-Forwarded-For is believed, as IPs or
    # networks separated by commas. Gunicorn reads the same FORWARDED_ALLOW_IPS variable.
    # Anyone else's X-Forwarded-For is ignored.
    forwarded_allow_ips: str = "127.0.0.1,::1"
    cors_origins: list[str] = ["http://localhost:5173"]
    cors_allow_credentials: bool = True
    log_level: str = "INFO"
    log_json: bool = False
    otel_enabled: bool = False
    otel_exporter_otlp_endpoint: str = ""
    sentry_dsn: str = ""  # error tracking; off when empty
    # /metrics on a live system: a bearer token for the scraper, or the scraper's network.
    metrics_token: str = ""
    metrics_allow_ips: list[str] = []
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
    # Who sends sign-in codes: live, console, disabled or fake (see identity/senders.py).
    # Left empty it means fake in tests and console on a developer's machine; a live
    # system must choose.
    otp_sender: Literal["", "fake", "console", "live", "disabled"] = ""
    otp_ttl_seconds: int = 300
    # Email for codes (OTP_SENDER=live): any SMTP service, such as SES, SendGrid or Zoho.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_tls: Literal["starttls", "ssl", "none"] = "starttls"
    smtp_timeout_seconds: int = 15
    # SMS for codes (OTP_SENDER=live): msg91, or http for any gateway with a JSON API.
    # The sender id and template must be registered on DLT, and SMS_OTP_TEXT must match
    # the registered template word for word.
    sms_provider: Literal["", "msg91", "http"] = ""
    sms_api_url: str = ""
    sms_auth_header: str = "authkey"
    sms_auth_value: str = ""
    sms_sender_id: str = ""
    sms_template_id: str = ""
    sms_dlt_template_id: str = ""
    sms_code_variable: str = "otp"  # MSG91: the template variable that holds the code
    sms_otp_text: str = (
        "{code} is your SkoolHaus code. It works for {minutes} minutes. Do not share it."
    )
    sms_body_template: str = (
        '{"to": "{to_digits}", "sender": "{sender}", "template_id": "{dlt_template_id}", '
        '"message": "{text}"}'
    )
    # Notices and results announcements by SMS or WhatsApp go only through a school's test
    # mode provider until this is switched on, once the school's real accounts are checked.
    comms_broadcast_live: bool = False
    jwt_private_key_pem: str = ""
    jwt_previous_public_keys_pem: list[str] = []
    jwt_key_file: str = ".keys/jwt_ed25519.pem"
    jwt_issuer: str = "skoolhaus"
    operator_token_minutes: int = 30
    platform_ops_ip_allowlist: list[str] = []  # CIDRs; required in production
    access_token_minutes: int = 15
    # Encryption keys: one key, or several separated by commas, newest first. Data is
    # written with the first and read with any, so a new key goes in front and the old one
    # stays until everything has been re-encrypted. Required outside local and test.
    totp_encryption_key: str = ""  # authenticator secrets
    # People (B3)
    # Aadhaar, PEN, APAAR ID, gateway and message provider secrets. PEN and APAAR ID also get
    # a keyed index made from it, so a lookup tries every key in the list.
    identity_encryption_key: str = ""
    # Audit: the key for fingerprints of sensitive values in the audit log (HMAC-SHA256).
    # Required outside local and test; changing it means old fingerprints no longer match.
    audit_hash_key: str = ""
    # Where uploaded and generated files go: local (FILES_DIR) or s3 (any S3-compatible
    # bucket; needed for more than one API server). See core/files/storage.py.
    files_backend: Literal["local", "s3"] = "local"
    files_dir: str = ".files"
    files_s3_bucket: str = ""
    files_s3_endpoint_url: str = ""  # empty for AWS; R2, MinIO or Spaces give theirs
    files_s3_region: str = ""
    files_s3_access_key_id: str = ""  # empty to use the server's own role
    files_s3_secret_access_key: str = ""
    files_s3_prefix: str = ""
    files_s3_sse: Literal["", "AES256", "aws:kms"] = ""
    files_max_bytes: int = 5 * 1024 * 1024
    file_link_seconds: int = 300

    def audit_key(self) -> bytes:
        """AUDIT_HASH_KEY; local and test runs without one use a key made from SECRET_KEY."""
        if self.audit_hash_key:
            return self.audit_hash_key.encode()
        return hashlib.sha256(b"audit-fingerprint|" + self.secret_key.encode()).digest()

    @property
    def is_deployed(self) -> bool:
        return self.app_env in ("staging", "production")

    @property
    def effective_otp_sender(self) -> str:
        if self.otp_sender:
            return self.otp_sender
        return {"test": "fake", "local": "console"}.get(self.app_env, "")

    def _check_otp(self) -> None:
        kind = self.effective_otp_sender
        if kind == "fake" and self.app_env != "test":
            raise ValueError("the fake OTP sender may only be used in tests")
        if self.is_deployed and kind in ("", "console"):
            raise ValueError(
                "OTP_SENDER must be live or disabled outside local and test "
                "(the fake OTP sender and the console are for development)"
            )
        if kind != "live":
            return
        if not self.smtp_host and not self.sms_provider:
            raise ValueError("OTP_SENDER=live needs SMTP_HOST or SMS_PROVIDER")
        if self.smtp_host:
            if not self.smtp_from:
                raise ValueError("SMTP_FROM must be set to send codes by email")
            if self.is_deployed and self.smtp_tls == "none":
                raise ValueError("SMTP_TLS=none is for local testing only")
        if self.sms_provider:
            if not self.sms_auth_value or not self.sms_sender_id:
                raise ValueError("SMS_AUTH_VALUE and SMS_SENDER_ID must be set to send SMS")
            if self.sms_provider == "msg91" and not self.sms_template_id:
                raise ValueError("SMS_TEMPLATE_ID must be set for MSG91")
            if self.sms_provider == "http":
                if not self.sms_api_url.startswith("https://") and self.is_deployed:
                    raise ValueError("SMS_API_URL must be an https address")
                if not self.sms_dlt_template_id:
                    raise ValueError("SMS_DLT_TEMPLATE_ID must be set for DLT")
                try:
                    json.loads(self.sms_body_template)
                except ValueError as exc:
                    raise ValueError("SMS_BODY_TEMPLATE must be JSON") from exc
            if "{code}" not in self.sms_otp_text:
                raise ValueError("SMS_OTP_TEXT must contain {code}")

    @model_validator(mode="after")
    def _check_safety(self) -> "Settings":
        if self.cors_allow_credentials and "*" in self.cors_origins:
            raise ValueError("CORS_ORIGINS may not contain '*' while credentials are allowed")
        if self.is_deployed:
            if "*" in self.forwarded_allow_ips:
                raise ValueError("FORWARDED_ALLOW_IPS must list the proxy networks, not '*'")
            if len(self.secret_key) < 32 or any(
                m in self.secret_key.lower() for m in _PLACEHOLDER_MARKERS
            ):
                raise ValueError("SECRET_KEY must be a real secret of at least 32 characters")
            if not self.jwt_private_key_pem:
                raise ValueError("JWT_PRIVATE_KEY_PEM must be set outside local and test")
            if not self.log_json:
                self.log_json = True
        self._check_otp()
        if self.is_deployed and len(self.audit_hash_key) < 32:
            raise ValueError("AUDIT_HASH_KEY must be a secret of at least 32 characters")
        if self.files_backend == "s3" and not self.files_s3_bucket:
            raise ValueError("FILES_S3_BUCKET must be set when FILES_BACKEND=s3")
        if self.app_env == "production" and not self.platform_ops_ip_allowlist:
            raise ValueError("PLATFORM_OPS_IP_ALLOWLIST must list the support office networks")
        if self.is_deployed:
            self._check_encryption_keys()
        return self

    def _check_encryption_keys(self) -> None:
        """Separate, real keys for stored secrets, never SECRET_KEY: rotating SECRET_KEY
        must not make Aadhaar numbers or authenticator secrets unreadable."""
        newest: dict[str, str] = {}
        for name in ("identity_encryption_key", "totp_encryption_key"):
            keys = [k.strip() for k in getattr(self, name).split(",") if k.strip()]
            env = name.upper()
            if not keys:
                raise ValueError(f"{env} must be set outside local and test")
            first = keys[0]
            if len(first) < 32 or any(m in first.lower() for m in _PLACEHOLDER_MARKERS):
                raise ValueError(f"{env} must be a real secret of at least 32 characters")
            if first == self.secret_key:
                raise ValueError(f"{env} must not be the same as SECRET_KEY")
            newest[name] = first
        if newest["identity_encryption_key"] == newest["totp_encryption_key"]:
            raise ValueError("IDENTITY_ENCRYPTION_KEY and TOTP_ENCRYPTION_KEY must differ")


@lru_cache
def get_settings() -> Settings:
    return Settings()
