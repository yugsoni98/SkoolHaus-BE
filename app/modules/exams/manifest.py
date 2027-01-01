from app.core.modules.manifest import ModuleManifest, PermissionDef
from app.modules.exams.settings import ExamsSettings

manifest = ModuleManifest(
    key="exams",
    name={"en": "Assessment and report cards", "hi": "मूल्यांकन और रिपोर्ट कार्ड"},
    version="0.1.0",
    kind="switchable",
    event_handlers="app.modules.exams.jobs",
    depends_on=("academic", "people", "audit"),
    settings_schema=ExamsSettings,
    router="app.modules.exams.router:router",
    extra_routers=(("app.modules.exams.me_router:router", "/me"),),
    unswitched_routers=("app.modules.exams.me_router:router",),
    permissions=(
        PermissionDef("exams.read", "See assessment plans, marks and results"),
        PermissionDef("exams.plan.manage", "Set up grade scales and assessment plans"),
        PermissionDef("exams.marks.enter", "Enter marks for the classes one teaches"),
        PermissionDef("exams.marks.approve", "Approve and reopen mark sheets", sensitive=True),
        PermissionDef("exams.results.publish", "Publish results to families", sensitive=True),
        PermissionDef("exams.hpc.enter", "Fill the holistic progress card"),
    ),
)
