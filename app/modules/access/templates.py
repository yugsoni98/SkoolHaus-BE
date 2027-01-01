"""Role templates copied into every new organisation. Later phases add their codes here."""

from dataclasses import dataclass


@dataclass(frozen=True)
class RoleTemplate:
    key: str
    name: dict[str, str]
    codes: tuple[str, ...]
    mfa_required: bool = False
    system: bool = False
    since: int = 1  # the template version that added it; older organisations get it then


_ADMIN = (
    "platform.school.read",
    "identity.account.read",
    "identity.account.invite",
    "identity.account.manage",
    "access.role.read",
    "access.role.manage",
    "access.assignment.read",
    "access.assignment.manage",
    "audit.event.read",
)

TEMPLATES: tuple[RoleTemplate, ...] = (
    RoleTemplate(
        "org_owner",
        {"en": "Organisation owner", "hi": "संस्था स्वामी"},
        (*_ADMIN, "platform.organisation.manage"),
        mfa_required=True,
        system=True,
    ),
    RoleTemplate(
        "school_admin", {"en": "School admin", "hi": "विद्यालय प्रशासक"}, _ADMIN, mfa_required=True
    ),
    RoleTemplate(
        "principal",
        {"en": "Principal", "hi": "प्रधानाचार्य"},
        (
            "platform.school.read",
            "identity.account.read",
            "access.role.read",
            "access.assignment.read",
            "audit.event.read",
        ),
        mfa_required=True,
    ),
    RoleTemplate(
        "accountant",
        {"en": "Accountant", "hi": "लेखाकार"},
        ("platform.school.read",),
        mfa_required=True,
    ),
    RoleTemplate(
        "class_teacher", {"en": "Class teacher", "hi": "कक्षा शिक्षक"}, ("platform.school.read",)
    ),
    RoleTemplate(
        "subject_teacher", {"en": "Subject teacher", "hi": "विषय शिक्षक"}, ("platform.school.read",)
    ),
    RoleTemplate(
        "front_desk",
        {"en": "Front desk", "hi": "स्वागत कक्ष"},
        ("platform.school.read", "identity.account.read"),
    ),
    RoleTemplate(
        "admission_officer",
        {"en": "Admission officer", "hi": "प्रवेश अधिकारी"},
        ("platform.school.read",),
        since=3,
    ),
    RoleTemplate(
        "hr",
        {"en": "HR", "hi": "मानव संसाधन"},
        ("platform.school.read", "identity.account.read"),
        mfa_required=True,
        since=3,
    ),
    RoleTemplate("guardian", {"en": "Parent or guardian", "hi": "अभिभावक"}, ()),
    RoleTemplate("student", {"en": "Student", "hi": "विद्यार्थी"}, ()),
)

BY_KEY = {t.key: t for t in TEMPLATES}
OWNER = "org_owner"

# Codes each phase adds to the templates. A new organisation gets every version; an existing
# role gets the versions after its own template_version at the next start, so codes a school
# removed from its copy earlier stay removed.
_B2_READ = (
    "academic.year.read",
    "academic.calendar.read",
    "academic.structure.read",
    "academic.subject.read",
)
_B2_ALL = (
    *_B2_READ,
    "platform.school.manage",
    "platform.setting.read",
    "platform.setting.manage",
    "platform.custom_field.read",
    "platform.custom_field.manage",
    "academic.year.manage",
    "academic.calendar.manage",
    "academic.structure.manage",
    "academic.subject.manage",
    "academic.assignment.read",
    "academic.assignment.manage",
)
_B3_ALL = (
    "people.student.read",
    "people.student.manage",
    "people.student.read_health",
    "people.student.read_identity",
    "people.student.read_social",
    "people.student.promote",
    "people.guardian.read",
    "people.guardian.manage",
    "people.staff.read",
    "people.staff.manage",
    "people.staff.read_checks",
    "people.document.read",
    "people.document.verify",
    "people.tc.issue",
    "people.import",
    "people.export",
    "admissions.application.read",
    "admissions.application.manage",
    "admissions.decide",
)

_B4_ALL = (
    "fees.structure.read",
    "fees.structure.manage",
    "fees.structure.approve",
    "fees.invoice.read",
    "fees.invoice.generate",
    "fees.payment.collect",
    "fees.payment.refund",
    "fees.concession.request",
    "fees.concession.approve",
    "fees.report.read",
)

_B5_ALL = (
    "attendance.read",
    "attendance.mark",
    "attendance.edit_late",
    "attendance.leave.approve",
    "attendance.report.read",
    "attendance.staff.read",
    "attendance.staff.manage",
    "attendance.device.manage",
)

_B6_ALL = (
    "comms.template.manage",
    "comms.message.read",
    "comms.usage.read",
    "comms.notice.read",
    "comms.notice.publish",
    "comms.provider.manage",
)

_B8_ALL = ("timetable.read", "timetable.manage", "timetable.publish", "timetable.substitute")

_B9_ALL = (
    "exams.read",
    "exams.plan.manage",
    "exams.marks.enter",
    "exams.marks.approve",
    "exams.results.publish",
    "exams.hpc.enter",
)

ADDITIONS: dict[int, dict[str, tuple[str, ...]]] = {
    2: {
        "org_owner": _B2_ALL,
        "school_admin": _B2_ALL,
        "principal": (
            *_B2_READ,
            "platform.setting.read",
            "platform.custom_field.read",
            "academic.assignment.read",
            "academic.calendar.manage",
            "academic.structure.manage",
            "academic.subject.manage",
            "academic.assignment.manage",
        ),
        "accountant": ("academic.year.read", "academic.structure.read"),
        "class_teacher": _B2_READ,
        "subject_teacher": _B2_READ,
        "front_desk": ("academic.year.read", "academic.calendar.read", "academic.structure.read"),
        "guardian": ("academic.calendar.read",),
        "student": ("academic.calendar.read",),
    },
    3: {
        "org_owner": _B3_ALL,
        "school_admin": _B3_ALL,
        "principal": tuple(c for c in _B3_ALL if c != "people.student.read_identity"),
        "accountant": (
            "people.student.read",
            "people.guardian.read",
            "people.student.read_social",
            "people.tc.issue",
        ),
        "class_teacher": (
            "people.student.read",
            "people.student.read_health",
            "people.guardian.read",
        ),
        "subject_teacher": ("people.student.read",),
        "front_desk": (
            "people.student.read",
            "people.guardian.read",
            "people.document.read",
            "admissions.application.read",
            "admissions.application.manage",
        ),
        "guardian": ("people.student.read", "people.guardian.read"),
        "student": ("people.student.read",),
        "admission_officer": (
            "academic.year.read",
            "academic.structure.read",
            "academic.calendar.read",
            "people.student.read",
            "people.student.manage",
            "people.guardian.read",
            "people.guardian.manage",
            "people.document.read",
            "people.document.verify",
            "admissions.application.read",
            "admissions.application.manage",
            "admissions.decide",
        ),
        "hr": ("people.staff.read", "people.staff.manage", "people.staff.read_checks"),
    },
    4: {
        "org_owner": (*_B4_ALL, "fees.gateway.manage"),
        "school_admin": (*_B4_ALL, "fees.gateway.manage"),
        "principal": _B4_ALL,
        "accountant": tuple(c for c in _B4_ALL if c != "fees.structure.approve"),
        "front_desk": ("fees.invoice.read", "fees.payment.collect"),
        "class_teacher": ("fees.invoice.read",),
        "guardian": ("fees.invoice.read",),
    },
    5: {
        "org_owner": _B5_ALL,
        "school_admin": _B5_ALL,
        "principal": _B5_ALL,
        "class_teacher": (
            "attendance.read",
            "attendance.mark",
            "attendance.leave.approve",
            "attendance.report.read",
        ),
        "subject_teacher": ("attendance.read", "attendance.mark"),
        "front_desk": ("attendance.read",),
        "hr": ("attendance.staff.read", "attendance.staff.manage"),
        "guardian": ("attendance.read",),
        "student": ("attendance.read",),
    },
    6: {
        "org_owner": _B6_ALL,
        "school_admin": _B6_ALL,
        "principal": _B6_ALL,
        "front_desk": ("comms.message.read", "comms.notice.read"),
        "class_teacher": ("comms.notice.read", "comms.notice.publish"),
        "accountant": ("comms.message.read",),
    },
    7: {
        "org_owner": _B8_ALL,
        "school_admin": _B8_ALL,
        "principal": _B8_ALL,
        "class_teacher": ("timetable.read",),
        "subject_teacher": ("timetable.read",),
        "front_desk": ("timetable.read",),
    },
    8: {
        "org_owner": _B9_ALL,
        "school_admin": _B9_ALL,
        "principal": _B9_ALL,
        "class_teacher": (
            "exams.read",
            "exams.marks.enter",
            "exams.marks.approve",
            "exams.hpc.enter",
        ),
        "subject_teacher": ("exams.read", "exams.marks.enter", "exams.hpc.enter"),
        "guardian": ("exams.read",),
        "student": ("exams.read",),
    },
    9: {
        "org_owner": ("people.privacy.manage",),
        "school_admin": ("people.privacy.manage",),
        "principal": ("people.privacy.manage",),
    },
    12: {
        "org_owner": ("fees.payment.cancel",),
        "school_admin": ("fees.payment.cancel",),
        "principal": ("fees.payment.cancel",),
        "accountant": ("fees.payment.cancel",),
    },
    13: {
        "org_owner": ("fees.late_fee.waive",),
        "school_admin": ("fees.late_fee.waive",),
        "principal": ("fees.late_fee.waive",),
    },
    # PEN and APAAR ID are shown only to those who need them.
    17: {
        r: ("people.student.read_ids",)
        for r in (
            "org_owner",
            "school_admin",
            "principal",
            "front_desk",
            "admission_officer",
            "class_teacher",
            "guardian",
            "student",
        )
    },
}
CURRENT_VERSION = max(ADDITIONS, default=1)


def codes_for(key: str, after_version: int = 0) -> tuple[str, ...]:
    """Every code of a template, or only those added after a version."""
    base = BY_KEY[key].codes if after_version < 1 else ()
    extra = tuple(
        c for v, adds in sorted(ADDITIONS.items()) if v > after_version for c in adds.get(key, ())
    )
    return tuple(dict.fromkeys((*base, *extra)))
