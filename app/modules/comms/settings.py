from pydantic import BaseModel, Field


class CommsSettings(BaseModel):
    channel_order: list[str] = ["push", "whatsapp", "sms", "email"]
    default_language: str = "en"
    quiet_start: str = Field("21:00", pattern=r"^\d{2}:\d{2}$")
    quiet_end: str = Field("07:00", pattern=r"^\d{2}:\d{2}$")
    fallback_minutes: int = Field(15, ge=1, le=24 * 60)
    monthly_cap: int | None = Field(None, ge=0)  # paise; none means no cap
    # Price per message in paise, by channel (and WhatsApp category). Set from the rate card.
    prices: dict[str, int] = {
        "push": 0,
        "email": 0,
        "sms": 0,
        "whatsapp_utility": 0,
        "whatsapp_marketing": 0,
    }
    absence_alerts: bool = True
    fee_reminders: bool = True
    payment_receipts: bool = True
    fee_due_days_before: int = Field(3, ge=0, le=30)
    fee_overdue_days_after: int = Field(7, ge=1, le=90)
    # How many days back a run looks for reminders a missed run didn't send. Each invoice is
    # still reminded once.
    fee_reminder_catch_up_days: int = Field(7, ge=0, le=30)
