from app.core.modules.manifest import ModuleManifest, PermissionDef
from app.modules.platform.settings import PlatformSettings

manifest = ModuleManifest(
    key="platform",
    name={"en": "Platform", "hi": "प्लेटफ़ॉर्म"},
    version="0.1.0",
    kind="core",
    depends_on=("system",),
    settings_schema=PlatformSettings,
    router="app.modules.platform.router:router",
    event_handlers="app.modules.platform.events",
    permissions=(
        PermissionDef("platform.school.read", "See schools of the organisation"),
        PermissionDef("platform.school.manage", "Change a school's profile, week and branding"),
        PermissionDef("platform.setting.read", "See module settings"),
        PermissionDef("platform.setting.manage", "Change module settings"),
        PermissionDef("platform.custom_field.read", "See custom field definitions"),
        PermissionDef("platform.custom_field.manage", "Add, change and retire custom fields"),
        PermissionDef(
            "platform.organisation.manage",
            "Change organisation settings, such as SkoolHaus support access",
        ),
    ),
)
