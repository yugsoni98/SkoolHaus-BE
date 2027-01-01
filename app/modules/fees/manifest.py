from app.core.modules.manifest import ModuleManifest, PermissionDef
from app.modules.fees.settings import FeesSettings

manifest = ModuleManifest(
    key="fees",
    name={"en": "Fees and payments", "hi": "शुल्क और भुगतान"},
    version="0.1.0",
    kind="switchable",
    event_handlers="app.modules.fees.background",
    depends_on=("people", "academic", "audit"),
    settings_schema=FeesSettings,
    router="app.modules.fees.router:router",
    extra_routers=(
        ("app.modules.fees.me_router:router", "/me"),
        ("app.modules.fees.webhook_router:router", "/fees/webhooks"),
    ),
    unswitched_routers=(
        "app.modules.fees.me_router:router",
        "app.modules.fees.webhook_router:router",
    ),
    permissions=(
        PermissionDef("fees.structure.read", "See fee heads and structures"),
        PermissionDef("fees.structure.manage", "Change fee heads and draft structures"),
        PermissionDef("fees.structure.approve", "Approve and lock fee structures"),
        PermissionDef("fees.invoice.read", "See invoices and student fee accounts"),
        PermissionDef("fees.invoice.generate", "Generate and cancel invoices"),
        PermissionDef("fees.payment.collect", "Take payments and print receipts"),
        PermissionDef(
            "fees.payment.refund", "Refund payments and mark cheques bounced", sensitive=True
        ),
        PermissionDef(
            "fees.payment.cancel",
            "Cancel receipts entered by mistake, or approve another's cancelling",
            sensitive=True,
        ),
        PermissionDef(
            "fees.late_fee.waive", "Waive late fees on an invoice, with the reason", sensitive=True
        ),
        PermissionDef("fees.concession.request", "Ask for a fee concession for a student"),
        PermissionDef(
            "fees.concession.approve", "Approve or reject fee concessions", sensitive=True
        ),
        PermissionDef("fees.report.read", "Run fee reports"),
        PermissionDef(
            "fees.gateway.manage", "Save the school's payment gateway keys", sensitive=True
        ),
    ),
)
