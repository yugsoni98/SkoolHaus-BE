"""Who delivers sign-in codes (invites, resets, parent sign-in, admission forms).

OTP_SENDER picks one:
- live: email over SMTP and SMS over an HTTP provider, each set up by its own settings.
  A code for a channel that is not set up is refused with a clear error.
- console: prints the code, for a developer's own machine. Refused on staging and
  production.
- disabled: codes are never sent; asking for one is refused with a clear error.
- fake: keeps codes in memory for the tests to read. Tests only.

SMS in India must go through a DLT-registered sender id and template, and the text must
match the registered template word for word, so the SMS text is a setting too. Two SMS
adapters: MSG91's flow API, and a generic HTTP adapter for any other gateway (URL, auth
header and a JSON body with placeholders).
"""

import asyncio
import json
import smtplib
import ssl
from dataclasses import dataclass, field
from email.message import EmailMessage
from typing import Any, Protocol

import httpx

from app.core.config import Settings
from app.core.http.errors import AppError
from app.core.logging import get_logger

log = get_logger(__name__)

# Tests swap in a mock transport, as comms/adapters.py does for WhatsApp.
TRANSPORT: httpx.AsyncBaseTransport | None = None
MSG91_FLOW_URL = "https://control.msg91.com/api/v5/flow"

PURPOSE_WORDS = {
    "sign_in": "sign-in",
    "invite": "invitation",
    "reset": "password reset",
    "admission_apply": "admission form",
}


class CodeNotSent(AppError):
    status_code = 503
    code = "auth.code_not_sent"
    message = "The code could not be sent. Please try again later."


class OtpSender(Protocol):
    async def send(self, destination: str, code: str, purpose: str, language: str) -> None: ...


def is_email(destination: str) -> bool:
    return "@" in destination


def sms_text(s: Settings, code: str) -> str:
    minutes = max(1, s.otp_ttl_seconds // 60)
    return s.sms_otp_text.format(code=code, minutes=minutes)


@dataclass
class FakeOtpSender:
    """Keeps codes in memory so tests can read them. Nothing leaves the process."""

    inbox: dict[str, list[str]] = field(default_factory=dict)

    async def send(self, destination: str, code: str, purpose: str, language: str) -> None:
        self.inbox.setdefault(destination, []).append(code)


class ConsoleOtpSender:
    """Prints the code, for local development only."""

    async def send(self, destination: str, code: str, purpose: str, language: str) -> None:
        print(f"[dev OTP] {purpose} code for {destination}: {code}")


class DisabledOtpSender:
    async def send(self, destination: str, code: str, purpose: str, language: str) -> None:
        raise CodeNotSent(
            "Sign-in codes are switched off on this system", code="auth.codes_disabled"
        )


class SmtpEmail:
    """Plain-text email over SMTP, with STARTTLS, TLS from the start, or none (local only)."""

    def __init__(self, s: Settings) -> None:
        self.s = s

    def _send_now(self, msg: EmailMessage) -> None:
        s = self.s
        ctx = ssl.create_default_context()
        smtp: smtplib.SMTP
        if s.smtp_tls == "ssl":
            smtp = smtplib.SMTP_SSL(
                s.smtp_host, s.smtp_port, timeout=s.smtp_timeout_seconds, context=ctx
            )
        else:
            smtp = smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=s.smtp_timeout_seconds)
        with smtp:
            smtp.ehlo()
            if s.smtp_tls == "starttls":
                smtp.starttls(context=ctx)
                smtp.ehlo()
            if s.smtp_username:
                smtp.login(s.smtp_username, s.smtp_password)
            smtp.send_message(msg)

    async def send(self, destination: str, code: str, purpose: str, language: str) -> None:
        s = self.s
        words = PURPOSE_WORDS.get(purpose, "SkoolHaus")
        minutes = max(1, s.otp_ttl_seconds // 60)
        msg = EmailMessage()
        msg["From"] = s.smtp_from
        msg["To"] = destination
        msg["Subject"] = f"Your {words} code: {code}"
        msg.set_content(
            f"Your {words} code is {code}.\n\n"
            f"It works for {minutes} minutes. Never share it with anyone, not even school "
            "staff.\n\nIf you did not ask for this code, you can ignore this email.\n"
        )
        try:
            await asyncio.to_thread(self._send_now, msg)
        except (OSError, smtplib.SMTPException) as exc:
            log.error("otp_email_failed", error=type(exc).__name__)
            raise CodeNotSent() from exc


def _fill(template: Any, values: dict[str, str]) -> Any:
    """Put values into every string of a JSON body template, so quotes stay escaped."""
    if isinstance(template, str):
        out = template
        for k, v in values.items():
            out = out.replace("{" + k + "}", v)
        return out
    if isinstance(template, dict):
        return {k: _fill(v, values) for k, v in template.items()}
    if isinstance(template, list):
        return [_fill(v, values) for v in template]
    return template


class HttpSms:
    """SMS through an HTTP gateway with a DLT-registered sender id and template."""

    def __init__(self, s: Settings) -> None:
        self.s = s

    def request(self, destination: str, code: str) -> tuple[str, dict[str, Any]]:
        s = self.s
        digits = destination.lstrip("+")
        if s.sms_provider == "msg91":
            body: dict[str, Any] = {
                "template_id": s.sms_template_id,
                "sender": s.sms_sender_id,
                "short_url": "0",
                "recipients": [{"mobiles": digits, s.sms_code_variable: code}],
            }
            if s.sms_dlt_template_id:
                body["DLT_TE_ID"] = s.sms_dlt_template_id
            return s.sms_api_url or MSG91_FLOW_URL, body
        values = {
            "to": destination,
            "to_digits": digits,
            "code": code,
            "text": sms_text(s, code),
            "sender": s.sms_sender_id,
            "template_id": s.sms_template_id,
            "dlt_template_id": s.sms_dlt_template_id,
        }
        return s.sms_api_url, _fill(json.loads(s.sms_body_template), values)

    async def send(self, destination: str, code: str, purpose: str, language: str) -> None:
        s = self.s
        url, body = self.request(destination, code)
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if s.sms_auth_header:
            headers[s.sms_auth_header] = s.sms_auth_value
        async with httpx.AsyncClient(timeout=15, transport=TRANSPORT) as c:
            try:
                r = await c.post(url, json=body, headers=headers)
            except httpx.HTTPError as exc:
                log.error("otp_sms_failed", error=type(exc).__name__)
                raise CodeNotSent() from exc
        if r.status_code >= 400:
            log.error("otp_sms_refused", status=r.status_code)
            raise CodeNotSent()
        if s.sms_provider == "msg91":
            try:
                ok = r.json().get("type") != "error"
            except ValueError:
                ok = True
            if not ok:
                log.error("otp_sms_refused", status=r.status_code)
                raise CodeNotSent()


class LiveOtpSender:
    """Email codes go by SMTP and phone codes by SMS, each only if set up."""

    def __init__(self, s: Settings) -> None:
        self.email = SmtpEmail(s) if s.smtp_host else None
        self.sms = HttpSms(s) if s.sms_provider else None

    async def send(self, destination: str, code: str, purpose: str, language: str) -> None:
        if is_email(destination):
            if self.email is None:
                raise CodeNotSent(
                    "Codes by email are not set up on this system", code="auth.email_not_set_up"
                )
            await self.email.send(destination, code, purpose, language)
            return
        if self.sms is None:
            raise CodeNotSent(
                "Codes by SMS are not set up on this system", code="auth.sms_not_set_up"
            )
        await self.sms.send(destination, code, purpose, language)


FAKE = FakeOtpSender()


def build_sender(s: Settings) -> OtpSender:
    kind = s.effective_otp_sender
    if kind == "fake":
        return FAKE
    if kind == "console":
        return ConsoleOtpSender()
    if kind == "live":
        return LiveOtpSender(s)
    return DisabledOtpSender()
