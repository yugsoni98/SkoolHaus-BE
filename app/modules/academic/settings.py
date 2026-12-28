from typing import Literal

from pydantic import BaseModel, Field, model_validator


class AcademicSettings(BaseModel):
    """Read school value, then organisation value, then these defaults."""

    section_normal_limit: int = Field(40, ge=1, le=80)
    section_hard_limit: int = Field(45, ge=1, le=80)
    use_pre_primary: bool = True
    pre_primary_names: Literal["nursery", "balvatika"] = "nursery"
    class_naming: Literal["digits", "roman"] = "digits"
    disabled_board_rules: list[str] = []

    @model_validator(mode="after")
    def _limits(self) -> "AcademicSettings":
        if self.section_hard_limit < self.section_normal_limit:
            raise ValueError("the hard limit can't be below the normal limit")
        return self
