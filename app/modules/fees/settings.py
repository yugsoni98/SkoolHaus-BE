from pydantic import BaseModel, Field, field_validator


def _check_pattern(v: str, year: int | str) -> str:
    from app.core.files.sequences import format_number

    if "{seq" not in v:
        raise ValueError("the pattern needs {seq}")
    try:
        format_number(v, short="ABC", year=year, seq=1)
    except (KeyError, IndexError, ValueError) as exc:
        raise ValueError("use only {short}, {year} and {seq}") from exc
    return v


class FeesSettings(BaseModel):
    # {year} on a receipt is the financial year, printed like 2026-27
    receipt_pattern: str = "{short}/R/{year}/{seq:05d}"
    invoice_pattern: str = "{short}/INV/{year}/{seq:05d}"
    rte_waiver_heads: list[str] = ["tuition", "development", "admission"]
    concession_needs_two_people: bool = True
    # Cancelling a receipt entered by mistake: one person asks, another approves.
    receipt_cancel_needs_two_people: bool = True
    online_provider: str = Field("fake", pattern="^(fake|razorpay|off)$")
    # The most one AutoPay charge may take. Under RBI's e-mandate rules a charge above
    # Rs 15,000 needs the payer's extra approval each time, so AutoPay stays at or below it.
    autopay_max: int = Field(1_500_000, ge=100, le=1_500_000)

    @field_validator("receipt_pattern")
    @classmethod
    def _receipt(cls, v: str) -> str:
        return _check_pattern(v, "2026-27")

    @field_validator("invoice_pattern")
    @classmethod
    def _invoice(cls, v: str) -> str:
        return _check_pattern(v, 2026)
