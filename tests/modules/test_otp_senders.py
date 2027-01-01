"""Sign-in codes leave the system by SMTP or an SMS gateway; fake and console stay local."""

import json
import socketserver
import threading
from collections.abc import Iterator
from email import message_from_bytes
from typing import Any

import httpx
import pytest
from httpx import AsyncClient
from pydantic import ValidationError

from app.core.config import Settings, get_settings
from app.modules.identity import otp, senders
from app.modules.identity.senders import CodeNotSent, build_sender

DEPLOYED = {
    "app_env": "production",
    "secret_key": "q" * 64,
    "jwt_private_key_pem": "pem",
    "platform_ops_ip_allowlist": ["203.0.113.0/24"],
    "identity_encryption_key": "i" * 44,
    "totp_encryption_key": "t" * 44,
    "audit_hash_key": "a" * 40,
}


class _SmtpHandler(socketserver.StreamRequestHandler):
    """Just enough SMTP to take one message: EHLO, MAIL, RCPT, DATA, QUIT."""

    def handle(self) -> None:
        box: list[dict[str, Any]] = self.server.box  # type: ignore[attr-defined]
        msg: dict[str, Any] = {"rcpt": []}
        self.wfile.write(b"220 fake ESMTP\r\n")
        while True:
            line = self.rfile.readline()
            if not line:
                return
            cmd = line.decode().strip()
            verb = cmd.split(" ", 1)[0].upper()
            if verb in ("EHLO", "HELO"):
                self.wfile.write(b"250-fake\r\n250 OK\r\n")
            elif verb == "MAIL":
                msg["from"] = cmd
                self.wfile.write(b"250 OK\r\n")
            elif verb == "RCPT":
                msg["rcpt"].append(cmd)
                self.wfile.write(b"250 OK\r\n")
            elif verb == "DATA":
                self.wfile.write(b"354 go ahead\r\n")
                data = b""
                while True:
                    chunk = self.rfile.readline()
                    if chunk in (b".\r\n", b".\n", b""):
                        break
                    data += chunk
                msg["data"] = data
                box.append(msg)
                self.wfile.write(b"250 queued\r\n")
            elif verb == "QUIT":
                self.wfile.write(b"221 bye\r\n")
                return
            else:
                self.wfile.write(b"250 OK\r\n")


@pytest.fixture
def smtp_server() -> Iterator[tuple[int, list[dict[str, Any]]]]:
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _SmtpHandler)
    server.box = []  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1], server.box  # type: ignore[attr-defined]
    finally:
        server.shutdown()
        server.server_close()


async def test_email_code_goes_out_by_smtp(smtp_server: tuple[int, list[Any]]) -> None:
    port, box = smtp_server
    s = Settings(
        app_env="local",
        otp_sender="live",
        smtp_host="127.0.0.1",
        smtp_port=port,
        smtp_tls="none",
        smtp_from="SkoolHaus <codes@example.in>",
    )
    await build_sender(s).send("parent@example.in", "482913", "reset", "en")
    assert len(box) == 1
    assert "parent@example.in" in box[0]["rcpt"][0]
    mail = message_from_bytes(box[0]["data"])
    assert mail["To"] == "parent@example.in"
    assert "482913" in mail["Subject"]
    assert "482913" in mail.get_payload()


async def test_smtp_down_is_a_clear_error() -> None:
    s = Settings(
        app_env="local",
        otp_sender="live",
        smtp_host="127.0.0.1",
        smtp_port=1,
        smtp_tls="none",
        smtp_from="codes@example.in",
        smtp_timeout_seconds=2,
    )
    with pytest.raises(CodeNotSent):
        await build_sender(s).send("parent@example.in", "482913", "reset", "en")


@pytest.fixture
def sms_calls(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    calls: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if b"refuse" in request.content:
            return httpx.Response(400, json={"type": "error", "message": "bad template"})
        return httpx.Response(200, json={"type": "success", "message": "queued"})

    monkeypatch.setattr(senders, "TRANSPORT", httpx.MockTransport(handle))
    return calls


async def test_msg91_flow_with_dlt_template(sms_calls: list[httpx.Request]) -> None:
    s = Settings(
        app_env="local",
        otp_sender="live",
        sms_provider="msg91",
        sms_auth_value="msg91-key",
        sms_sender_id="SKLHUS",
        sms_template_id="65f0c0ffee",
        sms_dlt_template_id="1107161234567890123",
    )
    await build_sender(s).send("+919876543210", "104233", "sign_in", "en")
    (req,) = sms_calls
    assert str(req.url) == "https://control.msg91.com/api/v5/flow"
    assert req.headers["authkey"] == "msg91-key"
    body = json.loads(req.content)
    assert body["template_id"] == "65f0c0ffee"
    assert body["sender"] == "SKLHUS"
    assert body["DLT_TE_ID"] == "1107161234567890123"
    assert body["recipients"] == [{"mobiles": "919876543210", "otp": "104233"}]


async def test_generic_gateway_fills_the_body_template(sms_calls: list[httpx.Request]) -> None:
    s = Settings(
        app_env="local",
        otp_sender="live",
        sms_provider="http",
        sms_api_url="https://sms.example.in/send",
        sms_auth_header="Authorization",
        sms_auth_value="Bearer abc",
        sms_sender_id="SKLHUS",
        sms_dlt_template_id="1107161234567890123",
        sms_otp_text='{code} is your "SkoolHaus" code for {minutes} minutes.',
    )
    await build_sender(s).send("+919876543210", "104233", "sign_in", "en")
    (req,) = sms_calls
    assert str(req.url) == "https://sms.example.in/send"
    assert req.headers["authorization"] == "Bearer abc"
    body = json.loads(req.content)
    assert body == {
        "to": "919876543210",
        "sender": "SKLHUS",
        "template_id": "1107161234567890123",
        "message": '104233 is your "SkoolHaus" code for 5 minutes.',
    }


async def test_gateway_refusal_is_a_clear_error(sms_calls: list[httpx.Request]) -> None:
    s = Settings(
        app_env="local",
        otp_sender="live",
        sms_provider="msg91",
        sms_auth_value="k",
        sms_sender_id="SKLHUS",
        sms_template_id="refuse",
    )
    with pytest.raises(CodeNotSent):
        await build_sender(s).send("+919876543210", "104233", "sign_in", "en")


async def test_channel_not_set_up_is_refused() -> None:
    s = Settings(
        app_env="local",
        otp_sender="live",
        smtp_host="127.0.0.1",
        smtp_from="codes@example.in",
    )
    with pytest.raises(CodeNotSent) as err:
        await build_sender(s).send("+919876543210", "104233", "sign_in", "en")
    assert err.value.code == "auth.sms_not_set_up"


async def test_disabled_refuses_instead_of_pretending() -> None:
    with pytest.raises(CodeNotSent) as err:
        await build_sender(Settings(app_env="local", otp_sender="disabled")).send(
            "+919876543210", "104233", "sign_in", "en"
        )
    assert err.value.code == "auth.codes_disabled"


def test_defaults_fake_only_in_tests_console_on_a_laptop() -> None:
    assert Settings(app_env="test").effective_otp_sender == "fake"
    assert Settings(app_env="local").effective_otp_sender == "console"
    with pytest.raises(ValidationError, match="fake OTP sender"):
        Settings(app_env="local", otp_sender="fake")


@pytest.mark.parametrize("kind", ["", "console", "fake"])
def test_production_refuses_fake_and_console(kind: str) -> None:
    with pytest.raises(ValidationError, match="OTP"):
        Settings(**DEPLOYED, otp_sender=kind)


def test_production_live_needs_its_settings() -> None:
    with pytest.raises(ValidationError, match="SMTP_HOST or SMS_PROVIDER"):
        Settings(**DEPLOYED, otp_sender="live")
    with pytest.raises(ValidationError, match="SMS_AUTH_VALUE"):
        Settings(**DEPLOYED, otp_sender="live", sms_provider="msg91")
    with pytest.raises(ValidationError, match="SMTP_TLS=none"):
        Settings(
            **DEPLOYED,
            otp_sender="live",
            smtp_host="smtp.example.in",
            smtp_from="codes@example.in",
            smtp_tls="none",
        )
    ok = Settings(
        **DEPLOYED,
        otp_sender="live",
        smtp_host="smtp.example.in",
        smtp_from="codes@example.in",
        sms_provider="msg91",
        sms_auth_value="k",
        sms_sender_id="SKLHUS",
        sms_template_id="t",
    )
    assert isinstance(build_sender(ok), senders.LiveOtpSender)


async def test_the_app_uses_the_chosen_sender(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real request reaches the sender that the settings name, and disabled says so."""
    from tests.identity_helpers import make_staff

    staff = await make_staff()
    monkeypatch.setattr(get_settings(), "otp_sender", "disabled")
    r = await client.post("/api/v1/auth/password/reset/request", json={"identifier": staff.phone})
    assert r.status_code == 503, r.text
    assert r.json()["error"]["code"] == "auth.codes_disabled"
    monkeypatch.setattr(get_settings(), "otp_sender", "fake")
    r = await client.post("/api/v1/auth/password/reset/request", json={"identifier": staff.phone})
    assert r.status_code == 200, r.text
    assert otp.fake_inbox()[f"+91{staff.phone}"]
