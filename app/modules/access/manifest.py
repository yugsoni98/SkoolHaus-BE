from app.core.modules.manifest import ModuleManifest, PermissionDef

manifest = ModuleManifest(
    key="access",
    name={"en": "Roles and access", "hi": "भूमिकाएँ और पहुँच"},
    version="0.1.0",
    kind="core",
    depends_on=("identity",),
    router="app.modules.access.router:router",
    extra_routers=(
        ("app.modules.access.me_router:router", "/me"),
        ("app.modules.access.jobs_router:router", "/jobs"),
    ),
    event_handlers="app.core.jobs.service",
    permissions=(
        PermissionDef("access.role.read", "See roles and what they allow"),
        PermissionDef("access.role.manage", "Create, change and delete roles"),
        PermissionDef("access.assignment.read", "See who holds which role"),
        PermissionDef("access.assignment.manage", "Give and remove roles"),
    ),
)
