"""Role templates copied into every new organisation. Later phases add their codes here."""

from dataclasses import dataclass


@dataclass(frozen=True)
class RoleTemplate:
    key: str
    name: dict[str, str]
    codes: tuple[str, ...]
    mfa_required: bool = False
    system: bool = False


_ADMIN = (
    "platform.school.read",
    "platform.module.manage",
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
    RoleTemplate("guardian", {"en": "Parent or guardian", "hi": "अभिभावक"}, ()),
    RoleTemplate("student", {"en": "Student", "hi": "विद्यार्थी"}, ()),
)

BY_KEY = {t.key: t for t in TEMPLATES}
OWNER = "org_owner"
