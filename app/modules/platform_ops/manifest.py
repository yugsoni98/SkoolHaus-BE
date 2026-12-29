from app.core.modules.manifest import ModuleManifest

# No permission codes: operator powers are not a role and can't be granted from a school.
manifest = ModuleManifest(
    key="platform_ops",
    name={"en": "SkoolHaus support", "hi": "SkoolHaus सहायता"},
    version="0.1.0",
    kind="core",
    depends_on=("identity", "audit"),
    extra_routers=(("app.modules.platform_ops.router:router", "/platform-ops"),),
)
