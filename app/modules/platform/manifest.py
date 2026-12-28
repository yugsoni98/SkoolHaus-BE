from app.core.modules.manifest import ModuleManifest, PermissionDef

manifest = ModuleManifest(
    key="platform",
    name={"en": "Platform", "hi": "प्लेटफ़ॉर्म"},
    version="0.1.0",
    kind="core",
    depends_on=("system",),
    router="app.modules.platform.router:router",
    event_handlers="app.modules.platform.events",
    permissions=(
        PermissionDef("platform.school.read", "See schools of the organisation"),
        PermissionDef("platform.school.manage", "Change a school's profile, week and branding"),
        PermissionDef("platform.module.manage", "Switch modules on or off for a school"),
        PermissionDef(
            "platform.organisation.manage",
            "Change organisation settings, such as ClassHive support access",
        ),
    ),
)
