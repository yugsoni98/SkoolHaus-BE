from app.core.modules.manifest import ModuleManifest, PermissionDef

manifest = ModuleManifest(
    key="identity",
    name={"en": "Accounts and sign-in", "hi": "खाते और साइन-इन"},
    version="0.1.0",
    kind="core",
    depends_on=("platform",),
    router="app.modules.identity.accounts_router:router",
    extra_routers=(
        ("app.modules.identity.auth_router:router", "/auth"),
        ("app.modules.identity.me_router:router", "/me"),
    ),
    permissions=(
        PermissionDef("identity.account.read", "See accounts in your scope"),
        PermissionDef("identity.account.invite", "Invite people to sign in"),
        PermissionDef("identity.account.manage", "Lock, unlock or disable accounts"),
    ),
)
