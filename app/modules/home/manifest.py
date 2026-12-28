from app.core.modules.manifest import ModuleManifest

manifest = ModuleManifest(
    key="home",
    name={"en": "App home screens", "hi": "ऐप होम"},
    version="0.1.0",
    kind="core",
    depends_on=("people", "academic"),
    extra_routers=(("app.modules.home.router:router", "/me"),),
)
