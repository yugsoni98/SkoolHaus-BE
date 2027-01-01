"""What the Settings screen needs to draw each module's settings as a form.

Built from each module's pydantic settings model, so a field added to a model shows up on
the screen without more work. A field's label and help come from its Field(title=...,
description=...) when the module gives them, else from LABELS below, else from its name.
"""

import re
from typing import Any

from pydantic import BaseModel

from app.core.modules.registry import ModuleRegistry

# (label, help, unit). Unit is shown beside the box, such as "paise" or "hours".
LABELS: dict[str, dict[str, tuple[str, str, str | None]]] = {
    "platform": {
        "job_file_days": (
            "Keep downloads made in the background",
            "Exports and other files made in the background can be downloaded for this many "
            "days, then they are cleared away. Make the file again after that.",
            "days",
        ),
    },
    "academic": {
        "section_normal_limit": (
            "Normal section size",
            "Pupils a section takes before the school is warned it is full.",
            "pupils",
        ),
        "section_hard_limit": (
            "Largest section size",
            "No more pupils than this can join a section. Can't be below the normal size.",
            "pupils",
        ),
        "use_pre_primary": (
            "Has pre-primary classes",
            "Offer nursery or Balvatika classes when setting up the year.",
            None,
        ),
        "pre_primary_names": (
            "Pre-primary class names",
            "Nursery, LKG, UKG, or Balvatika 1 to 3 as in NEP 2020.",
            None,
        ),
        "class_naming": ("Class names", "Write classes as 1, 2, 3 or as I, II, III.", None),
        "disabled_board_rules": (
            "Board subject rules turned off",
            "Keys of the board's subject rules this school doesn't follow, one per line.",
            None,
        ),
    },
    "attendance": {
        "mode": (
            "How attendance is taken",
            "Once a day, or in every period.",
            None,
        ),
        "periods_per_day": (
            "Periods in a day",
            "Used when attendance is taken in every period.",
            "periods",
        ),
        "edit_window_hours": (
            "Time to correct a register",
            "How long after the day a teacher can still change the register.",
            "hours",
        ),
        "late_counts_present": (
            "Late counts as present",
            "A pupil marked late counts towards attendance.",
            None,
        ),
        "minimum_percent": (
            "Minimum attendance",
            "Pupils below this are listed as short of attendance.",
            "%",
        ),
        "absence_alert": (
            "Tell families of an absence",
            "Send the family a message when a pupil is marked absent.",
            None,
        ),
        "staff_day_starts": (
            "Staff day starts at",
            "The time staff are expected in, as HH:MM.",
            None,
        ),
        "staff_half_day_hours": (
            "Hours for a half day",
            "Staff who are in for fewer hours than this get a half day.",
            "hours",
        ),
    },
    "timetable": {
        "max_periods_per_day": (
            "Most periods a teacher takes in a day",
            "The timetable maker keeps each teacher at or below this.",
            "periods",
        ),
        "max_in_a_row": (
            "Most periods in a row",
            "Periods a teacher takes back to back before a free one.",
            "periods",
        ),
        "max_same_subject_per_day": (
            "Most periods of one subject in a day",
            "For one class.",
            "periods",
        ),
        "tries": (
            "Attempts when making a timetable",
            "More attempts can find a better timetable but take longer.",
            None,
        ),
    },
    "fees": {
        "receipt_pattern": (
            "Receipt number pattern",
            "Use {short} for the school's short name, {year} for the financial year "
            "and {seq} for the running number, such as {seq:05d} for 00001.",
            None,
        ),
        "invoice_pattern": (
            "Invoice number pattern",
            "Use {short}, {year} and {seq}, as for receipts.",
            None,
        ),
        "rte_waiver_heads": (
            "Fee heads waived under RTE",
            "Pupils admitted under RTE aren't charged these heads, one per line.",
            None,
        ),
        "concession_needs_two_people": (
            "Concessions need a second person",
            "One person asks for a concession and another approves it.",
            None,
        ),
        "receipt_cancel_needs_two_people": (
            "Cancelling a receipt needs a second person",
            "One person asks to cancel a receipt entered by mistake and another approves it.",
            None,
        ),
        "online_provider": (
            "Online payments",
            "Test mode (fake), Razorpay once the school's own account is set up, or off.",
            None,
        ),
        "autopay_max": (
            "Largest AutoPay charge",
            "In paise (100 paise is Rs 1). RBI allows up to Rs 15,000 without the payer's "
            "approval each time.",
            "paise",
        ),
    },
    "comms": {
        "channel_order": (
            "Channels to try, in order",
            "push, whatsapp, sms and email, one per line. The next is tried if one fails.",
            None,
        ),
        "default_language": (
            "Default language",
            "The language code messages use when a family hasn't picked one, such as en or hi.",
            None,
        ),
        "quiet_start": (
            "Quiet hours start",
            "No messages go out between the start and end of quiet hours, as HH:MM.",
            None,
        ),
        "quiet_end": ("Quiet hours end", "Messages held back go out after this, as HH:MM.", None),
        "fallback_minutes": (
            "Wait before the next channel",
            "How long to wait for a message to be delivered before trying the next channel.",
            "minutes",
        ),
        "monthly_cap": (
            "Monthly spending limit",
            "In paise (100 paise is Rs 1). Leave blank for no limit.",
            "paise",
        ),
        "prices": (
            "Price per message",
            "In paise, by channel, from the provider's rate card.",
            "paise",
        ),
        "absence_alerts": ("Absence messages", "Send families absence messages.", None),
        "fee_reminders": ("Fee reminders", "Remind families of fees due and overdue.", None),
        "payment_receipts": (
            "Payment receipts",
            "Send families a message when a payment is received.",
            None,
        ),
        "fee_due_days_before": (
            "Remind before the due date",
            "Days before a fee is due that the reminder goes.",
            "days",
        ),
        "fee_overdue_days_after": (
            "Remind after the due date",
            "Days after a fee is overdue that the next reminder goes.",
            "days",
        ),
    },
    "people": {
        "admission_number_pattern": (
            "Admission number pattern",
            "Use {short} for the school's short name, {year} for the year and {seq} for "
            "the running number, such as {seq:04d} for 0001.",
            None,
        ),
        "roll_number_order": (
            "Roll numbers in order of",
            "How pupils are numbered in a section.",
            None,
        ),
        "tc_serial_pattern": (
            "Transfer certificate number pattern",
            "Use {short}, {year} and {seq}.",
            None,
        ),
        "employee_code_pattern": (
            "Employee code pattern",
            "Use {short}, {year} and {seq}.",
            None,
        ),
        "data_request_days": (
            "Days to answer a data request",
            "The school answers a family's request for a copy, correction or deletion of "
            "their data within this many days.",
            "days",
        ),
        "last_class": (
            "Last class",
            "Pupils of this class pass out at the end-of-year promotion. Blank means class 12.",
            None,
        ),
    },
    "admissions": {
        "age_cutoff_month": (
            "Age cut-off month",
            "Age for admission is counted on this month and day of the year.",
            None,
        ),
        "age_cutoff_day": ("Age cut-off day", "Day of the cut-off month.", None),
        "class_1_min_age": ("Youngest age for class 1", "In whole years.", "years"),
        "rte_percent": (
            "Seats kept for RTE",
            "Share of entry-class seats kept for RTE admissions.",
            "%",
        ),
        "rte_rounding": (
            "Rounding RTE seats",
            "Round the RTE seat count up, down or to the nearest.",
            None,
        ),
        "rte_entry_grades": (
            "RTE entry classes",
            "Grade codes that take RTE admissions, one per line, such as pp1 or 1.",
            None,
        ),
        "screening_from_grade": (
            "Tests and interviews from class",
            "No tests or interviews for admission below this grade.",
            None,
        ),
        "defect_days": (
            "Days to fix a form",
            "Days a family gets to fix a problem found in their application.",
            "days",
        ),
    },
}

# Nice names for choices, where the stored value alone would puzzle someone.
CHOICE_LABELS: dict[str, str] = {
    "daily": "Once a day",
    "period": "Every period",
    "nursery": "Nursery, LKG, UKG",
    "balvatika": "Balvatika 1 to 3",
    "digits": "1, 2, 3",
    "roman": "I, II, III",
    "fake": "Test mode",
    "razorpay": "Razorpay",
    "off": "Off",
    "first_name": "First name",
    "last_name": "Last name",
    "admission_number": "Admission number",
    "gender_name": "Girls first, then by name",
    "up": "Up",
    "down": "Down",
    "nearest": "Nearest",
}

_CHOICE_PATTERN = re.compile(r"^\^\(([\w|]+)\)\$$")
_TIME_PATTERN = r"^\d{2}:\d{2}$"


def _humanise(key: str) -> str:
    return key.replace("_", " ").capitalize()


def _field_type(prop: dict[str, Any]) -> dict[str, Any]:
    """The form type of one JSON schema property, with its limits."""
    out: dict[str, Any] = {}
    options = prop.get("anyOf")
    if options:
        kinds = [o for o in options if o.get("type") != "null"]
        out["nullable"] = len(kinds) < len(options)
        prop = {**prop, **kinds[0]} if len(kinds) == 1 else prop
        if len(kinds) != 1:
            return {**out, "type": "json"}
    kind = prop.get("type")
    for src, dst in (
        ("minimum", "minimum"),
        ("maximum", "maximum"),
        ("maxLength", "max_length"),
        ("pattern", "pattern"),
    ):
        if src in prop:
            out[dst] = prop[src]
    if "enum" in prop:
        return {**out, "type": "choice", "choices": list(prop["enum"])}
    if kind == "string":
        match = _CHOICE_PATTERN.match(prop.get("pattern", ""))
        if match:
            out.pop("pattern", None)
            return {**out, "type": "choice", "choices": match.group(1).split("|")}
        if prop.get("pattern") == _TIME_PATTERN:
            return {**out, "type": "time"}
        return {**out, "type": "text"}
    if kind in ("boolean", "integer", "number"):
        return {**out, "type": kind}
    if kind == "array" and prop.get("items", {}).get("type") == "string":
        items = prop["items"]
        return {**out, "type": "list", **({"choices": items["enum"]} if "enum" in items else {})}
    if kind == "object" and isinstance(prop.get("additionalProperties"), dict):
        value = prop["additionalProperties"].get("type")
        if value in ("integer", "number", "string", "boolean"):
            return {**out, "type": "map", "value_type": value}
    return {**out, "type": "json"}


def describe(module_key: str, schema: type[BaseModel]) -> list[dict[str, Any]]:
    """One entry per field, in the model's order."""
    props = schema.model_json_schema()["properties"]
    defaults = schema().model_dump(mode="json")
    labels = LABELS.get(module_key, {})
    fields = []
    for key, info in schema.model_fields.items():
        label, help_text, unit = labels.get(key, (None, None, None))
        field: dict[str, Any] = {
            "key": key,
            "label": info.title or label or _humanise(key),
            "help": info.description or help_text or "",
            "unit": unit,
            "default": defaults[key],
            "nullable": False,
            **_field_type(props.get(key, {})),
        }
        if "choices" in field:
            field["choice_labels"] = {c: CHOICE_LABELS.get(c, c) for c in field["choices"]}
        fields.append(field)
    return fields


def schema_for(registry: ModuleRegistry) -> list[dict[str, Any]]:
    """Every module that has settings, in the registry's order."""
    return [
        {
            "key": m.key,
            "name": m.name,
            "kind": m.kind,
            "fields": describe(m.key, m.settings_schema),
        }
        for m in registry.manifests
        if m.settings_schema is not None
    ]
