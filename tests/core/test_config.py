import pytest
from pydantic import ValidationError

from app.core.config import Settings


def test_local_defaults_are_accepted() -> None:
    assert Settings(app_env="local").app_env == "local"


@pytest.mark.parametrize("env", ["staging", "production"])
def test_placeholder_secret_refused_when_deployed(env: str) -> None:
    with pytest.raises(ValidationError, match="SECRET_KEY"):
        Settings(app_env=env, secret_key="change_me_in_production")


def test_short_secret_refused_when_deployed() -> None:
    with pytest.raises(ValidationError, match="SECRET_KEY"):
        Settings(app_env="production", secret_key="short")


def test_wildcard_cors_with_credentials_refused() -> None:
    with pytest.raises(ValidationError, match="CORS"):
        Settings(cors_origins=["*"], cors_allow_credentials=True)


def test_json_logs_forced_when_deployed() -> None:
    s = Settings(
        app_env="production",
        secret_key="q" * 64,
        log_json=False,
        jwt_private_key_pem="pem",
        otp_sender="disabled",
        platform_ops_ip_allowlist=["203.0.113.0/24"],
        audit_hash_key="a" * 40,
    )
    assert s.log_json is True


def test_support_network_list_required_in_production() -> None:
    with pytest.raises(ValidationError, match="PLATFORM_OPS_IP_ALLOWLIST"):
        Settings(
            app_env="production",
            secret_key="q" * 64,
            jwt_private_key_pem="pem",
            otp_sender="disabled",
            audit_hash_key="a" * 40,
        )


def test_signing_key_required_when_deployed() -> None:
    with pytest.raises(ValidationError, match="JWT_PRIVATE_KEY_PEM"):
        Settings(app_env="production", secret_key="q" * 64)


def test_fake_otp_sender_refused_when_deployed() -> None:
    with pytest.raises(ValidationError, match="fake OTP sender"):
        Settings(
            app_env="staging",
            secret_key="q" * 64,
            jwt_private_key_pem="pem",
        )


def test_audit_hash_key_required_when_deployed() -> None:
    with pytest.raises(ValidationError, match="AUDIT_HASH_KEY"):
        Settings(
            app_env="staging",
            secret_key="q" * 64,
            jwt_private_key_pem="pem",
            otp_sender="disabled",
        )
    assert Settings(app_env="local").audit_key()  # local runs make one from SECRET_KEY
