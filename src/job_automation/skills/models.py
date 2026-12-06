"""Public skill data contract used by Candidate extraction."""

from pydantic import BaseModel


class CandidateSkill(BaseModel):
    skill_id: str
    proficiency: str | None = None
