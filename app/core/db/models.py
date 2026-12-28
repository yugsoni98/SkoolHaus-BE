"""Import every model so Alembic and the registry see the full metadata."""

from app.core.db.base import Base


def load_all_models() -> type[Base]:
    import app.core.events.models
    import app.core.files.models
    import app.core.modules.models
    import app.modules.academic.models
    import app.modules.access.models
    import app.modules.admissions.models
    import app.modules.attendance.models
    import app.modules.comms.models
    import app.modules.exams.models
    import app.modules.fees.models
    import app.modules.identity.models
    import app.modules.people.models
    import app.modules.platform.models
    import app.modules.platform_ops.models
    import app.modules.timetable.models  # noqa: F401

    return Base
