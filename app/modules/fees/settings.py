from pydantic import BaseModel, Field


class FeesSettings(BaseModel):
    receipt_pattern: str = "{short}/R/{year}/{seq:05d}"
    invoice_pattern: str = "{short}/INV/{year}/{seq:05d}"
    rte_waiver_heads: list[str] = ["tuition", "development", "admission"]
    concession_needs_two_people: bool = True
    online_provider: str = Field("fake", pattern="^(fake|razorpay|off)$")
