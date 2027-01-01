from typing import Literal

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
    # How percent concessions add up on one fee line. "in_turn": each is worked out on what
    # the ones before it left (10% then 20% of 1,000 is 100 then 180). "on_gross": each is
    # worked out on the full fee (100 and 200). The RTE waiver always comes first, then the
    # codes in concession_order, then any others by code; fixed amounts come after percents.
    concession_mode: Literal["in_turn", "on_gross"] = "in_turn"
    concession_order: list[str] = Field(default_factory=list, max_length=50)
    # The state pays back an RTE seat's fee up to its own per-child amount for the year
    # (RTE Act s.12(2)), in paise; 0 means the claim is not capped.
    rte_claim_cap_per_child: int = Field(0, ge=0, le=10**10)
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
