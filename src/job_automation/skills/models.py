"""Public candidate skill contract."""

from typing import Annotated, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ModelWrapValidatorHandler,
    StringConstraints,
    ValidationError,
    model_validator,
)


class CandidateSkill(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    candidate_skill_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    category: str | None = None
    years_of_experience: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    position_ids: list[str] = Field(default_factory=list)
    project_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="wrap")
    @classmethod
    def _hide_unknown_fields(cls, data: object, handler: ModelWrapValidatorHandler[Self]) -> Self:
        try:
            return handler(data)
        except ValidationError as exc:
            if any(error["type"] == "extra_forbidden" for error in exc.errors(include_input=False)):
                raise ValueError("candidate:invalid_fields") from None
            raise
