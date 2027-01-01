"""Message templates. A body names its values as {{student}}, {{date}} and so on.

- SMS: India's DLT system needs the exact registered text, with each value written
  {#var#}. SkoolHaus keeps the named form and gives the registered form back to copy into
  the DLT portal. At most five values of up to 30 characters each.
- WhatsApp: an approved template takes its values by position, {{1}}, {{2}} and so on, in
  the order they appear in the body here.
- Push and email can use the built-in text below with no registration.

A school's own template wins over the organisation's, which wins over the built-in one.
"""

import re
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.http.errors import ValidationFailed
from app.modules.comms.models import MessageTemplate

VAR = re.compile(r"\{\{\s*([a-z_]+)\s*\}\}")
SMS_MAX_VARS = 5
SMS_MAX_VALUE = 30

KEYS = (
    "absence_alert",
    "fee_due",
    "fee_overdue",
    "payment_receipt",
    "notice",
    "results_published",
)

BUILT_IN: dict[tuple[str, str], tuple[str | None, str]] = {
    ("absence_alert", "en"): (
        "Absent today",
        "Dear parent, {{student}} is marked absent at {{school}} today, {{date}}. "
        "Please contact the class teacher if this is a mistake.",
    ),
    ("absence_alert", "hi"): (
        "आज अनुपस्थित",
        "प्रिय अभिभावक, {{student}} आज {{date}} को {{school}} में अनुपस्थित दर्ज हैं। "
        "गलती हो तो कक्षा अध्यापक से संपर्क करें।",
    ),
    ("fee_due", "en"): (
        "Fee due soon",
        "Dear parent, {{amount}} for {{student}} ({{label}}) is due on {{date}}. - {{school}}",
    ),
    ("fee_due", "hi"): (
        "शुल्क देय",
        "प्रिय अभिभावक, {{student}} का {{label}} शुल्क {{amount}} {{date}} तक देय है। - {{school}}",
    ),
    ("fee_overdue", "en"): (
        "Fee overdue",
        "Dear parent, {{amount}} for {{student}} ({{label}}) was due on {{date}} and is "
        "still open. - {{school}}",
    ),
    ("fee_overdue", "hi"): (
        "शुल्क बकाया",
        "प्रिय अभिभावक, {{student}} का {{label}} शुल्क {{amount}} {{date}} को देय था और "
        "अभी बाकी है। - {{school}}",
    ),
    ("payment_receipt", "en"): (
        "Payment received",
        "Received {{amount}} for {{student}}, receipt {{receipt}}. Thank you. - {{school}}",
    ),
    ("payment_receipt", "hi"): (
        "भुगतान प्राप्त",
        "{{student}} के लिए {{amount}} प्राप्त हुए, रसीद {{receipt}}। धन्यवाद। - {{school}}",
    ),
    ("notice", "en"): ("New notice", "{{school}}: {{title}}. Open the app to read it."),
    ("notice", "hi"): ("नई सूचना", "{{school}}: {{title}}। पढ़ने के लिए ऐप खोलें।"),
    ("results_published", "en"): (
        "Results published",
        "{{school}}: {{student}}'s {{exam}} results are out. Open the app to see the report card.",
    ),
    ("results_published", "hi"): (
        "परिणाम घोषित",
        "{{school}}: {{student}} का {{exam}} परिणाम घोषित हो गया है। रिपोर्ट कार्ड देखने के लिए ऐप खोलें।",
    ),
}


@dataclass(frozen=True)
class Resolved:
    key: str
    channel: str
    language: str
    subject: str | None
    body: str
    dlt_template_id: str | None = None
    sender: str | None = None
    whatsapp_name: str | None = None
    whatsapp_language: str | None = None
    category: str = "utility"


def names(body: str) -> list[str]:
    """Values in the order they first appear."""
    return list(dict.fromkeys(VAR.findall(body)))


def check(channel: str, body: str, dlt_id: str | None, whatsapp_name: str | None) -> None:
    found = names(body)
    if not found and "{{" in body:
        raise ValidationFailed("Write values as {{name}}", code="comms.template_values")
    if channel == "sms":
        if not dlt_id:
            raise ValidationFailed(
                "An SMS template needs its DLT template id", code="comms.dlt_required"
            )
        if len(VAR.findall(body)) > SMS_MAX_VARS:
            raise ValidationFailed(
                f"An SMS template takes at most {SMS_MAX_VARS} values", code="comms.sms_values"
            )
    if channel == "whatsapp" and not whatsapp_name:
        raise ValidationFailed(
            "A WhatsApp template needs its approved template name", code="comms.whatsapp_name"
        )


def dlt_text(body: str) -> str:
    """The text to register on the DLT portal."""
    return VAR.sub("{#var#}", body)


def sms_value(value: Any) -> str:
    """One value as DLT takes it: on one line, and at most SMS_MAX_VALUE characters, cut with
    a plain "..." (the single-character ellipsis isn't in the GSM alphabet, so it turns the
    message into a Unicode one that no longer matches the registered template)."""
    v = " ".join(str(value).split())
    v = v.replace("\u2026", "...")
    if len(v) > SMS_MAX_VALUE:
        v = v[: SMS_MAX_VALUE - 3].rstrip() + "..."
    return v


def sms_values(values: dict[str, Any]) -> dict[str, str]:
    """Every value cut to DLT's limits, for the text and for a provider that sends the
    values on their own."""
    return {k: sms_value(v) for k, v in values.items()}


def render(body: str, values: dict[str, Any], channel: str) -> str:
    if channel == "sms":
        values = sms_values(values)

    def one(m: re.Match[str]) -> str:
        return str(values.get(m.group(1), ""))

    return VAR.sub(one, body)


def positional(body: str, values: dict[str, Any]) -> list[str]:
    """WhatsApp parameters {{1}}..{{n}} in the order the names appear."""
    return [str(values.get(n, "")) for n in VAR.findall(body)]


async def resolve(
    db: AsyncSession,
    org_id: uuid.UUID,
    school_id: uuid.UUID,
    key: str,
    channel: str,
    languages: list[str],
) -> Resolved | None:
    rows = (
        (
            await db.execute(
                select(MessageTemplate).where(
                    MessageTemplate.org_id == org_id,
                    MessageTemplate.key == key,
                    MessageTemplate.channel == channel,
                    MessageTemplate.status == "approved",
                    (MessageTemplate.school_id == school_id) | MessageTemplate.school_id.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    for lang in languages:
        mine = [r for r in rows if r.language == lang]
        mine.sort(key=lambda r: r.school_id is None)  # the school's own first
        if mine:
            r = mine[0]
            return Resolved(
                key,
                channel,
                lang,
                r.subject,
                r.body,
                r.dlt_template_id,
                r.sender,
                r.whatsapp_name,
                r.whatsapp_language or lang,
                r.category,
            )
        if channel in ("push", "email") and (key, lang) in BUILT_IN:
            subject, body = BUILT_IN[(key, lang)]
            return Resolved(key, channel, lang, subject, body)
    return None


def template_out(t: MessageTemplate) -> dict[str, Any]:
    return {
        "id": str(t.id),
        "school_id": str(t.school_id) if t.school_id else None,
        "key": t.key,
        "channel": t.channel,
        "language": t.language,
        "subject": t.subject,
        "body": t.body,
        "values": names(t.body),
        "dlt_template_id": t.dlt_template_id,
        "sender": t.sender,
        "dlt_text": dlt_text(t.body) if t.channel == "sms" else None,
        "whatsapp_name": t.whatsapp_name,
        "whatsapp_language": t.whatsapp_language,
        "category": t.category,
        "status": t.status,
    }
