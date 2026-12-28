from app.core.modules.manifest import ModuleManifest

manifest = ModuleManifest(
    key="system",
    name={"en": "System", "hi": "सिस्टम"},
    version="0.1.0",
    kind="core",
    router="app.modules.system.router:router",
)
