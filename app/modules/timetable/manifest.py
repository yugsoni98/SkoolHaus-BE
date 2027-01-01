from app.core.modules.manifest import ModuleManifest, PermissionDef
from app.modules.timetable.settings import TimetableSettings

manifest = ModuleManifest(
    key="timetable",
    name={"en": "Timetable", "hi": "समय सारणी"},
    version="0.1.0",
    kind="switchable",
    event_handlers="app.modules.timetable.jobs",
    depends_on=("academic", "people", "audit"),
    settings_schema=TimetableSettings,
    router="app.modules.timetable.router:router",
    extra_routers=(("app.modules.timetable.me_router:router", "/me"),),
    unswitched_routers=("app.modules.timetable.me_router:router",),
    permissions=(
        PermissionDef("timetable.read", "See timetables"),
        PermissionDef("timetable.manage", "Build and change timetables, rooms and bells"),
        PermissionDef("timetable.publish", "Publish a timetable"),
        PermissionDef("timetable.substitute", "Arrange substitutions"),
    ),
)
