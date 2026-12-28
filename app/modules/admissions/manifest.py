from app.core.modules.manifest import ModuleManifest, PermissionDef
from app.modules.people.settings import AdmissionsSettings

manifest = ModuleManifest(
    key="admissions",
    name={"en": "Admissions", "hi": "प्रवेश"},
    version="0.1.0",
    kind="core",
    depends_on=("people", "academic"),
    settings_schema=AdmissionsSettings,
    router="app.modules.admissions.router:router",
    extra_routers=(("app.modules.admissions.public_router:router", "/public/admissions"),),
    permissions=(
        PermissionDef("admissions.application.read", "See enquiries and applications"),
        PermissionDef("admissions.application.manage", "Add and change enquiries and applications"),
        PermissionDef("admissions.decide", "Seat plans, draws, offers and rejections"),
    ),
)
