from app.core.modules.manifest import ModuleManifest, PermissionDef

manifest = ModuleManifest(
    key="audit",
    name={"en": "Audit log", "hi": "ऑडिट लॉग"},
    version="0.1.0",
    kind="core",
    depends_on=("access",),
    router="app.modules.audit.router:router",
    event_handlers="app.modules.audit.jobs",
    permissions=(PermissionDef("audit.event.read", "Read the organisation's audit log"),),
)
