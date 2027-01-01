from pydantic import BaseModel, Field


class ExamsSettings(BaseModel):
    """A school's own exam rules and how families hear about results. Each rule is off
    until the school switches it on."""

    # CBSE best of five: overall percent and result from the five best subjects, for the
    # classes listed, with at least this many languages among the five.
    best_of_five: bool = False
    best_of_five_grades: list[str] = Field(default_factory=lambda: ["10", "12"], max_length=20)
    best_of_five_languages: int = Field(1, ge=0, le=2)
    # Grace marks: up to grace_max_marks in all, over at most grace_max_subjects subjects,
    # given only when they make the pupil pass.
    grace_marks: bool = False
    grace_max_marks: int = Field(5, ge=1, le=20)
    grace_max_subjects: int = Field(1, ge=1, le=5)
    # Telling families when results are published: a notice in the app (with a push where
    # the app is installed), and also SMS or WhatsApp where the school picks it.
    results_notice: bool = True
    results_by_sms_whatsapp: bool = False
