from app.core.modules.manifest import ModuleManifest, PermissionDef
from app.modules.comms.settings import CommsSettings

manifest = ModuleManifest(
    key="comms",
    name={"en": "Messages and notices", "hi": "संदेश और सूचनाएँ"},
    version="0.1.0",
    kind="switchable",
    depends_on=("people", "academic", "audit"),
    settings_schema=CommsSettings,
    router="app.modules.comms.router:router",
    extra_routers=(
        ("app.modules.comms.me_router:router", "/me"),
        ("app.modules.comms.webhook_router:router", "/comms/webhooks"),
    ),
    unswitched_routers=(
        "app.modules.comms.me_router:router",
        "app.modules.comms.webhook_router:router",
    ),
    event_handlers=("app.modules.comms.events", "app.modules.comms.background"),
    permissions=(
        PermissionDef("comms.template.manage", "Change message templates"),
        PermissionDef("comms.message.read", "See messages sent and what became of them"),
        PermissionDef("comms.usage.read", "See message counts and costs"),
        PermissionDef("comms.notice.read", "See notices and who read them"),
        PermissionDef("comms.notice.publish", "Write and publish notices"),
        PermissionDef("comms.provider.manage", "Save message provider keys", sensitive=True),
    ),
)
