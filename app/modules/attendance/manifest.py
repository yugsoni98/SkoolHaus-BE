from app.core.modules.manifest import ModuleManifest, PermissionDef
from app.modules.attendance.settings import AttendanceSettings

manifest = ModuleManifest(
    key="attendance",
    name={"en": "Attendance", "hi": "उपस्थिति"},
    version="0.1.0",
    kind="switchable",
    depends_on=("people", "academic", "audit"),
    settings_schema=AttendanceSettings,
    router="app.modules.attendance.router:router",
    event_handlers="app.modules.attendance.jobs",
    extra_routers=(
        ("app.modules.attendance.me_router:router", "/me"),
        ("app.modules.attendance.device_router:router", "/attendance/iclock"),
    ),
    unswitched_routers=(
        "app.modules.attendance.me_router:router",
        "app.modules.attendance.device_router:router",
    ),
    permissions=(
        PermissionDef("attendance.read", "See attendance registers and summaries"),
        PermissionDef("attendance.mark", "Take attendance for a section"),
        PermissionDef("attendance.edit_late", "Change attendance after the edit window"),
        PermissionDef("attendance.leave.approve", "Approve or reject pupils' leave"),
        PermissionDef("attendance.report.read", "Run attendance reports"),
        PermissionDef("attendance.staff.read", "See staff attendance"),
        PermissionDef("attendance.staff.manage", "Correct staff attendance and staff leave"),
        PermissionDef(
            "attendance.device.manage", "Register punch machines and their users", sensitive=True
        ),
    ),
)
