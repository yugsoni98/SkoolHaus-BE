from app.core.modules.manifest import ModuleManifest, PermissionDef
from app.modules.people.settings import PeopleSettings

manifest = ModuleManifest(
    key="people",
    name={"en": "Students, guardians and staff", "hi": "विद्यार्थी, अभिभावक और कर्मचारी"},
    version="0.1.0",
    kind="core",
    depends_on=("platform", "access", "audit", "academic"),
    settings_schema=PeopleSettings,
    router="app.modules.people.router:router",
    event_handlers=("app.modules.people.retention", "app.modules.people.jobs"),
    extra_routers=(
        ("app.modules.people.files_router:router", "/files"),
        ("app.modules.people.me_router:router", "/me"),
    ),
    permissions=(
        PermissionDef("people.student.read", "See student records and enrolments"),
        PermissionDef("people.student.manage", "Add and change students and enrolments"),
        PermissionDef(
            "people.student.read_health", "See health and disability details", sensitive=True
        ),
        PermissionDef("people.student.read_identity", "See full Aadhaar numbers", sensitive=True),
        PermissionDef(
            "people.student.read_social",
            "See category, minority and income details",
            sensitive=True,
        ),
        PermissionDef("people.student.read_ids", "See PEN and APAAR ID numbers"),
        PermissionDef("people.student.promote", "Run the end-of-year promotion"),
        PermissionDef("people.guardian.read", "See guardians and their links"),
        PermissionDef("people.guardian.manage", "Change guardians, links and restrictions"),
        PermissionDef("people.staff.read", "See staff profiles"),
        PermissionDef("people.staff.manage", "Change staff profiles"),
        PermissionDef(
            "people.staff.read_checks", "See and record staff safety checks", sensitive=True
        ),
        PermissionDef("people.document.read", "See uploaded documents"),
        PermissionDef("people.document.verify", "Upload, verify and reject documents"),
        PermissionDef("people.tc.issue", "Issue transfer certificates"),
        PermissionDef("people.import", "Import students and guardians from a file"),
        PermissionDef("people.export", "Export student data, such as the UDISE+ file"),
        PermissionDef(
            "people.privacy.manage", "Answer families' data requests and make data copies"
        ),
    ),
)
