from app.core.modules.manifest import ModuleManifest, PermissionDef
from app.modules.academic.settings import AcademicSettings

manifest = ModuleManifest(
    key="academic",
    name={"en": "Academic structure", "hi": "शैक्षणिक संरचना"},
    version="0.1.0",
    kind="core",
    depends_on=("platform", "access", "audit"),
    settings_schema=AcademicSettings,
    router="app.modules.academic.router:router",
    event_handlers="app.modules.academic.jobs",
    extra_routers=(("app.modules.academic.me_router:router", "/me"),),
    permissions=(
        PermissionDef("academic.year.read", "See academic years and terms"),
        PermissionDef("academic.year.manage", "Create, change, roll over and activate years"),
        PermissionDef("academic.calendar.read", "See the school calendar and holidays"),
        PermissionDef("academic.calendar.manage", "Change the school calendar"),
        PermissionDef("academic.structure.read", "See classes, sections, streams and houses"),
        PermissionDef("academic.structure.manage", "Change classes, sections, streams and houses"),
        PermissionDef("academic.subject.read", "See subjects and class subject plans"),
        PermissionDef("academic.subject.manage", "Change subjects and class subject plans"),
        PermissionDef("academic.assignment.read", "See who teaches what"),
        PermissionDef("academic.assignment.manage", "Assign teachers to sections and subjects"),
    ),
)
