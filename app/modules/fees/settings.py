from pydantic import BaseModel, Field


class FeesSettings(BaseModel):
    receipt_pattern: str = "{short}/R/{year}/{seq:05d}"
    invoice_pattern: str = "{short}/INV/{year}/{seq:05d}"
    rte_waiver_heads: list[str] = ["tuition", "development", "admission"]
    concession_needs_two_people: bool = True
    online_provider: str = Field("fake", pattern="^(fake|razorpay|off)$")
    # The most one AutoPay charge may take. Under RBI's e-mandate rules a charge above
    # Rs 15,000 needs the payer's extra approval each time, so AutoPay stays at or below it.
    autopay_max: int = Field(1_500_000, ge=100, le=1_500_000)
