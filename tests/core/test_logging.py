import json
from collections.abc import Iterator

import pytest

from app.core.logging import configure_logging, get_logger, mask_text


def test_mask_text_masks_phone_and_email() -> None:
    out = mask_text("call 9876543210 or mail asha.verma@example.com")
    assert "9876543210" not in out
    assert "98******10" in out
    assert "asha.verma@" not in out
    assert "a***@example.com" in out


@pytest.fixture
def json_logs() -> Iterator[None]:
    configure_logging("INFO", json=True)
    yield
    configure_logging("INFO", json=False)


@pytest.mark.usefixtures("json_logs")
def test_secrets_never_reach_log_output(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO", json=True)
    log = get_logger("t")
    log.info(
        "login_attempt",
        password="Hunter2!secret",
        otp="482913",
        token="eyJhbGciOiJIUzI1NiJ9.payload.sig",
        nested={"authorization": "Bearer abc.def", "phone": "+91 9123456789"},
    )
    out = capsys.readouterr().out
    for secret in (
        "Hunter2!secret",
        "482913",
        "eyJhbGciOiJIUzI1NiJ9",
        "Bearer abc.def",
        "9123456789",
    ):
        assert secret not in out
    line = json.loads(out.strip().splitlines()[-1])
    assert line["password"] == "***"
    assert line["nested"]["authorization"] == "***"
