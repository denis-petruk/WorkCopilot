"""Candidate identity, confirmed facts, and readiness invariants."""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from datetime import date, datetime
from typing import Annotated, Any, ClassVar, Final, Literal, Self, TypeVar
from urllib.parse import urlparse

import pycountry
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ModelWrapValidatorHandler,
    StringConstraints,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

from job_automation.candidate.domain.dates import (
    EducationEndStatus,
    PartialDate,
    PartialDateStr,
    parse_iso_partial_date,
)
from job_automation.shared.errors import CandidateInvariantError, CandidateNotReadyError
from job_automation.skills.domain.models import CandidateSkill

NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
_PERSON_NAME = re.compile(r"[^\W\d_](?:[^\W\d_]|[ '\u2019.\-])*")


def plausible_person_name(value: str | None) -> bool:
    """Letters, spaces, hyphens, apostrophes and dots only: rejects pasted commands, paths and numbers."""
    text = (value or "").strip()
    return 0 < len(text) <= 60 and _PERSON_NAME.fullmatch(text) is not None
SchemaVersion = Literal[3]
IntakeStatus = Literal["draft", "in_review", "ready"]
EntityKind = Literal["employment", "position", "project", "skill", "education", "credential", "language", "link"]
_PROSE_MARKERS = ".!?;"


def is_prose_employment_type(value: str) -> bool:
    """Detect a sentence that a model placed in the short employment-type label."""
    stripped = value.strip()
    return len(stripped) > 40 or len(stripped.split()) > 4 or any(char in stripped for char in _PROSE_MARKERS)


def is_http_url(value: str) -> bool:
    """Require an absolute HTTP(S) URL for every stored link."""
    parsed = urlparse(value.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


_ModelT = TypeVar("_ModelT", bound=BaseModel)


def hide_unknown_fields(data: object, handler: ModelWrapValidatorHandler[_ModelT]) -> _ModelT:
    try:
        return handler(data)
    except ValidationError as exc:
        if any(error["type"] == "extra_forbidden" for error in exc.errors(include_input=False)):
            raise ValueError("candidate:invalid_fields") from None
        raise


class CandidateModel(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    @model_validator(mode="wrap")
    @classmethod
    def _hide_unknown_fields(cls, data: object, handler: ModelWrapValidatorHandler[Self]) -> Self:
        return hide_unknown_fields(data, handler)


class Location(CandidateModel):
    street: str | None = None
    unit: str | None = None
    city: str | None = None
    region: str | None = None
    postal_code: str | None = None
    country: NonBlank | None = None


class PersonalInfo(CandidateModel):
    first_name: NonBlank | None = None
    middle_name: str | None = None
    last_name: NonBlank | None = None
    preferred_name: NonBlank | None = None
    location: Location | None = None
    phone_number: str | None = None
    email: str | None = None
    date_of_birth: date | None = None

    @field_validator("email")
    @classmethod
    def _valid_email(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
            raise CandidateInvariantError("personal_info.email:invalid_syntax")
        return value

    @field_validator("date_of_birth")
    @classmethod
    def _valid_birth_date(cls, value: date | None, info: ValidationInfo) -> date | None:
        upper = info.context.get("reference_date") if isinstance(info.context, dict) else None
        if value is not None and (value < date(1900, 1, 1) or (isinstance(upper, date) and value > upper)):
            raise CandidateInvariantError("personal_info.date_of_birth:out_of_range")
        return value

    def compute_age(self, reference_date: date) -> int | None:
        birth = self.date_of_birth
        if birth is None:
            return None
        if birth > reference_date:
            raise CandidateInvariantError("personal_info.date_of_birth:out_of_range")
        return (
            reference_date.year - birth.year - ((reference_date.month, reference_date.day) < (birth.month, birth.day))
        )


class WorkAuthorization(CandidateModel):
    country_code: str
    authorized: bool
    requires_sponsorship: bool | None = None
    authorization_type: str | None = None
    valid_until: PartialDateStr | None = None
    source: Literal["human_confirmed", "resume_default"] = "human_confirmed"
    confirmed_at: datetime

    @field_validator("country_code")
    @classmethod
    def _iso_country(cls, value: str) -> str:
        code = value.strip().upper()
        if pycountry.countries.get(alpha_2=code) is None:
            raise CandidateInvariantError("work_authorization.country_code:invalid_iso_code")
        return code


class ApplicationProfile(CandidateModel):
    """Rollback note: extra keys are forbidden, so before reverting remove ``pronouns`` from stored profile JSON.

    Work authorizations with ``source: resume_default`` must also be removed from stored JSON before a revert.
    """

    work_authorizations: list[WorkAuthorization] = Field(default_factory=list)
    notice_period_days: int = Field(default=0, ge=0)
    available_from: PartialDateStr | None = None
    pronouns: str | None = None

    @field_validator("work_authorizations")
    @classmethod
    def _country_scope(cls, value: list[WorkAuthorization]) -> list[WorkAuthorization]:
        if len({entry.country_code for entry in value}) != len(value):
            raise CandidateInvariantError("application_profile.work_authorizations:duplicate_country")
        return value


class Link(CandidateModel):
    link_id: NonBlank
    type: NonBlank
    url: NonBlank

    @field_validator("url")
    @classmethod
    def _http_url(cls, value: str) -> str:
        if not is_http_url(value):
            raise CandidateInvariantError("link.url:invalid_scheme")
        return value.strip()


class _DatedRange(CandidateModel):
    start_date: PartialDateStr | None = None
    end_date: PartialDateStr | None = None

    @model_validator(mode="after")
    def _chronological(self) -> Self:
        if not parse_iso_partial_date(self.start_date).precedes_or_equals(parse_iso_partial_date(self.end_date)):
            raise CandidateInvariantError("date_range:invalid_order")
        return self


PositionLocation = Literal["remote"] | Location


class Position(_DatedRange):
    position_id: NonBlank
    title: NonBlank
    employment_type: str | None = None
    location: PositionLocation | None = None
    is_current: bool | None = None
    highlights: list[str] = Field(default_factory=list)

    @field_validator("employment_type")
    @classmethod
    def _concise_employment_type(cls, value: str | None) -> str | None:
        if value is not None and is_prose_employment_type(value):
            raise CandidateInvariantError("position.employment_type:invalid_prose")
        return value

    @model_validator(mode="after")
    def _current_has_no_end(self) -> Self:
        if self.end_date is not None and self.is_current is not False:
            raise CandidateInvariantError("position.is_current:end_date_conflict")
        return self


class Employment(CandidateModel):
    employment_id: NonBlank
    company: NonBlank
    positions: list[Position] = Field(default_factory=list)


class Project(CandidateModel):
    project_id: NonBlank
    name: NonBlank
    description: str | None = None
    highlights: list[str] = Field(default_factory=list)
    links: list[Link] = Field(default_factory=list)
    tech_stack: str | None = None  # D8; no schema_version bump (stays 3)


class Education(_DatedRange):
    education_id: NonBlank
    institution: NonBlank
    program: str | None = None
    credential: str | None = None
    location: str | None = None
    end_date_status: EducationEndStatus | None = None
    coursework: list[str] = Field(default_factory=list)


class Credential(CandidateModel):
    credential_id: NonBlank
    name: NonBlank
    issuer: str | None = None
    date: PartialDateStr | None = None
    description: str | None = None


class Language(CandidateModel):
    language_id: NonBlank
    name: NonBlank
    proficiency: str | None = None


AmbiguousEntity = Employment | Position | Project | CandidateSkill | Education | Credential | Language | Link
ConflictValue = str | int | float | bool | Location | list[str] | None
ValueType = Literal["string", "number", "boolean", "string_list", "location", "position_location"]
EntityRef = tuple[EntityKind, str | None, AmbiguousEntity]
ENTITY_ID_FIELDS: dict[type[AmbiguousEntity], str] = {
    Employment: "employment_id",
    Position: "position_id",
    Project: "project_id",
    CandidateSkill: "candidate_skill_id",
    Education: "education_id",
    Credential: "credential_id",
    Language: "language_id",
    Link: "link_id",
}
ENTITY_KINDS: dict[type[AmbiguousEntity], EntityKind] = {
    Employment: "employment",
    Position: "position",
    Project: "project",
    CandidateSkill: "skill",
    Education: "education",
    Credential: "credential",
    Language: "language",
    Link: "link",
}
ENTITY_TYPES: dict[EntityKind, type[AmbiguousEntity]] = {
    "employment": Employment,
    "position": Position,
    "project": Project,
    "skill": CandidateSkill,
    "education": Education,
    "credential": Credential,
    "language": Language,
    "link": Link,
}
ENTITY_COLLECTIONS: dict[EntityKind, str] = {
    "employment": "employment",
    "project": "projects",
    "education": "education",
    "credential": "credentials",
    "skill": "skills",
    "language": "languages",
    "link": "links",
}
SKILL_REF_FIELDS: tuple[str, ...] = ("position_ids", "project_ids", "education_ids", "credential_ids")


def entity_id(entity: AmbiguousEntity) -> str:
    value: object = getattr(entity, ENTITY_ID_FIELDS[type(entity)])
    assert isinstance(value, str)
    return value


class IntakeGap(CandidateModel):
    gap_id: NonBlank
    field_key: NonBlank
    reason: NonBlank
    blocking: bool
    detail: str | None = None


class MergeAmbiguity(CandidateModel):
    ambiguity_id: NonBlank
    entity_kind: EntityKind
    parent_entity_id: str | None = None
    candidate_entity_ids: list[NonBlank]
    incoming_entity: AmbiguousEntity
    linked_skill_names: tuple[str, ...] = ()
    linked_project_ids: tuple[str, ...] = ()
    resolution_status: Literal["pending", "merged_into_existing", "created_new", "discarded"] = "pending"
    resolved_target_id: str | None = None
    resolved_at: datetime | None = None

    @model_validator(mode="after")
    def _right_entity_kind(self) -> Self:
        if ENTITY_KINDS[type(self.incoming_entity)] != self.entity_kind:
            raise CandidateInvariantError("merge_ambiguity:entity_kind_mismatch")
        if self.entity_kind == "position" and not (self.parent_entity_id and self.parent_entity_id.strip()):
            raise CandidateInvariantError("merge_ambiguity:parent_required")
        if self.entity_kind not in ("position", "link") and self.parent_entity_id is not None:
            raise CandidateInvariantError("merge_ambiguity:unexpected_parent")
        if len(set(self.candidate_entity_ids)) != len(self.candidate_entity_ids):
            raise CandidateInvariantError("merge_ambiguity:duplicate_targets")
        status = self.resolution_status
        if (status == "pending") != (self.resolved_at is None):
            raise CandidateInvariantError("merge_ambiguity:resolution_timestamp_mismatch")
        if status in ("pending", "discarded") and self.resolved_target_id is not None:
            raise CandidateInvariantError("merge_ambiguity:unexpected_resolved_target")
        if status == "created_new" and self.resolved_target_id != entity_id(self.incoming_entity):
            raise CandidateInvariantError("merge_ambiguity:invalid_created_target")
        if status == "merged_into_existing" and self.resolved_target_id not in self.candidate_entity_ids:
            raise CandidateInvariantError("merge_ambiguity:invalid_merge_target")
        return self


class MergeConflict(CandidateModel):
    conflict_id: NonBlank
    target_entity_id: str | None = None
    field_key: NonBlank
    value_type: ValueType
    existing_value: ConflictValue
    incoming_value: ConflictValue
    resolution_status: Literal["pending", "kept_confirmed", "accepted_incoming", "custom_edited"] = "pending"
    resolved_at: datetime | None = None

    _value_classes: ClassVar[dict[ValueType, tuple[type[object], ...]]] = {
        "string": (str,),
        "number": (int, float),
        "boolean": (bool,),
        "location": (Location,),
        "position_location": (str, Location),
        "string_list": (list,),
    }

    @model_validator(mode="after")
    def _right_value_type(self) -> Self:
        if (self.resolution_status == "pending") != (self.resolved_at is None):
            raise CandidateInvariantError("merge_conflict:resolution_timestamp_mismatch")
        if not is_valid_editable_field_key(self.field_key, target_entity_id=self.target_entity_id):
            raise CandidateInvariantError("merge_conflict:invalid_field_key")
        for value in (self.existing_value, self.incoming_value):
            if value is None:
                continue
            right_type = type(value) in self._value_classes[self.value_type]
            if self.value_type == "position_location" and isinstance(value, str):
                right_type = value == "remote"
            if isinstance(value, list):
                right_type = right_type and all(isinstance(entry, str) for entry in value)
            if not right_type:
                raise CandidateInvariantError("merge_conflict:value_type_mismatch")
        return self


class ConflictResolution(CandidateModel):
    conflict_id: NonBlank
    action: Literal["keep_confirmed", "accept_incoming", "custom_edit"]
    custom_value: ConflictValue = None

    @model_validator(mode="after")
    def _valid_action(self) -> Self:
        if (self.action == "custom_edit") != ("custom_value" in self.model_fields_set):
            raise CandidateInvariantError("conflict_resolution:invalid_custom_value")
        return self


class AmbiguityResolution(CandidateModel):
    ambiguity_id: NonBlank
    action: Literal["merge_into_existing", "create_new", "discard"]
    target_entity_id: NonBlank | None = None

    @model_validator(mode="after")
    def _valid_action(self) -> Self:
        if (self.action == "merge_into_existing") != (self.target_entity_id is not None):
            raise CandidateInvariantError("ambiguity_resolution:invalid_target")
        return self


class ReviewReadinessSnapshot(CandidateModel):
    base_revision: int = Field(ge=0)
    upfront_facts_reviewed: bool
    pending_blocking_gap_count: int = Field(ge=0)
    pending_ambiguity_count: int = Field(ge=0)
    pending_conflict_count: int = Field(ge=0)


# Raised when what may be read from a résumé gets stricter: an older profile is reviewed again before a model call.
SEND_REVIEW_VERSION: Final = 1


class Candidate(CandidateModel):
    candidate_id: NonBlank
    schema_version: SchemaVersion = 3
    revision: int = Field(default=0, ge=0)
    intake_status: IntakeStatus = "draft"
    master_artifact_id: str | None = None
    send_review_version: int = 0
    reviewed_resume_sha256: str | None = None  # of the lines the owner approved at the last load
    typed_ids: frozenset[str] = frozenset()  # entries the owner added by hand
    private_line_hashes: frozenset[str] = frozenset()  # lines the owner marked, pre-marked on the next load
    personal_info: PersonalInfo = Field(default_factory=PersonalInfo)
    application_profile: ApplicationProfile = Field(default_factory=ApplicationProfile)
    professional_summary: str | None = None
    links: list[Link] = Field(default_factory=list)
    employment: list[Employment] = Field(default_factory=list)
    projects: list[Project] = Field(default_factory=list)
    skills: list[CandidateSkill] = Field(default_factory=list)
    education: list[Education] = Field(default_factory=list)
    credentials: list[Credential] = Field(default_factory=list)
    languages: list[Language] = Field(default_factory=list)
    interests: list[str] = Field(default_factory=list)
    confirmed_fields: frozenset[str] = frozenset()
    cleared_fields: frozenset[str] = frozenset()
    deleted_entity_keys: frozenset[str] = frozenset()
    confirmed_at: datetime | None = None

    @property
    def needs_resume_review(self) -> bool:
        """A résumé was loaded by a version that could keep lines the owner never saw."""
        return self.master_artifact_id is not None and self.send_review_version < SEND_REVIEW_VERSION

    @property
    def review_stamp(self) -> str:
        """Which checked résumé a document is written from."""
        return f"{self.send_review_version}:{self.reviewed_resume_sha256 or ''}"

    def resume_entries(self) -> tuple[str, ...]:
        """One line per entry that was read from the résumé, for the owner's eyes only."""
        return (
            *(f"Work: {p.title}, {e.company}" for e in self.employment for p in e.positions),
            *(f"Project: {p.name}" for p in self.projects),
            *(f"Education: {', '.join(filter(None, (e.program, e.institution)))}" for e in self.education),
            *(f"Credential: {c.name}" for c in self.credentials),
            *([f"Skills: {', '.join(s.name for s in self.skills)}"] if self.skills else []),
            *([f"Interests: {', '.join(self.interests)}"] if self.interests else []),
            *([f"Summary: {self.professional_summary}"] if self.professional_summary else []),
        )

    def without_resume_content(self) -> Candidate:
        """Contact details and the owner's answers stay; everything read from the résumé is read again."""
        mine = ("personal_info.", "application_profile")
        return self.model_copy(update={
            "professional_summary": None, "links": [], "employment": [], "projects": [], "skills": [],
            "education": [], "credentials": [], "languages": [], "interests": [],
            "confirmed_fields": frozenset(f for f in self.confirmed_fields if f.startswith(mine)),
            "cleared_fields": frozenset(f for f in self.cleared_fields if f.startswith(mine)),
        })  # fmt: skip

    def supported_by(self, approved: str, held_back: Sequence[str]) -> Candidate:
        """Only what the newly approved text supports; a typed entry stays unless a held back line holds it."""
        return _Support(self, approved, held_back).prune()

    def entities(self) -> Iterator[EntityRef]:
        for kind, field in ENTITY_COLLECTIONS.items():
            rows: list[AmbiguousEntity] = getattr(self, field)
            for row in rows:
                yield kind, None, row
                if isinstance(row, Employment):
                    for position in row.positions:
                        yield "position", row.employment_id, position
                elif isinstance(row, Project):
                    for link in row.links:
                        yield "link", row.project_id, link

    @model_validator(mode="after")
    def _valid_entity_references(self) -> Self:
        ids: set[str] = set()
        position_ids: set[str] = set()
        project_ids: set[str] = set()
        education_ids: set[str] = set()
        credential_ids: set[str] = set()
        for kind, _, row in self.entities():
            row_id = entity_id(row)
            if row_id in ids:
                raise CandidateInvariantError("candidate.entities:duplicate_id")
            ids.add(row_id)
            if kind == "position":
                position_ids.add(row_id)
            elif kind == "project":
                project_ids.add(row_id)
            elif kind == "education":
                education_ids.add(row_id)
            elif kind == "credential":
                credential_ids.add(row_id)
        valid = {
            "position_ids": position_ids,
            "project_ids": project_ids,
            "education_ids": education_ids,
            "credential_ids": credential_ids,
        }
        for skill in self.skills:
            for field in SKILL_REF_FIELDS:
                linked: list[str] = getattr(skill, field)
                if len(set(linked)) != len(linked) or not set(linked) <= valid[field]:
                    raise CandidateInvariantError("candidate.skills:invalid_entity_reference")
        return self

    def missing_required_fields(self) -> tuple[str, ...]:
        facts = self.personal_info
        return tuple(
            key
            for key, value in (
                ("personal_info.first_name", facts.first_name),
                ("personal_info.last_name", facts.last_name),
                ("personal_info.location.country", facts.location.country if facts.location else None),
            )
            if not value
        )

    def confirm_ready(self, now: datetime, *, review_state: ReviewReadinessSnapshot) -> Candidate:
        if (
            self.intake_status not in ("in_review", "ready")
            or review_state.base_revision != self.revision
            or not review_state.upfront_facts_reviewed
            or self.missing_required_fields()
            or review_state.pending_blocking_gap_count
            or review_state.pending_ambiguity_count
            or review_state.pending_conflict_count
        ):
            raise CandidateNotReadyError("candidate:review_incomplete")
        fields = set(self.confirmed_fields)
        for prefix, model in (("personal_info", self.personal_info), ("application_profile", self.application_profile)):
            fields.update(populated_paths(model, prefix))
        if self.interests:
            fields.add("interests")
        if self.professional_summary:
            fields.add("professional_summary")
        for kind, _, row in self.entities():
            fields.update(
                populated_paths(
                    row,
                    f"{kind}:{entity_id(row)}",
                    exclude={ENTITY_ID_FIELDS[type(row)], "positions", "links"},
                )
            )
        return self.model_copy(
            update={"intake_status": "ready", "confirmed_at": now, "confirmed_fields": frozenset(fields)}
        )


def populated_paths(
    model: BaseModel, prefix: str, *, exclude: frozenset[str] | set[str] = frozenset()
) -> Iterator[str]:
    for name in type(model).model_fields.keys() - exclude:
        value: object = getattr(model, name)
        if value is None or value == "" or value == [] or (isinstance(value, PartialDate) and value.kind == "unknown"):
            continue
        key = f"{prefix}.{name}"
        if isinstance(value, Location) and ":" not in prefix:
            yield from populated_paths(value, key)
        else:
            yield key


def is_valid_editable_field_key(field_key: str, *, target_entity_id: str | None = None) -> bool:
    parts = field_key.split(".")
    where = parts[0]
    if ":" in where:
        kind, row_id = where.split(":", maxsplit=1)
        model_cls = ENTITY_TYPES.get(kind) if kind in ENTITY_TYPES else None
        if not row_id or model_cls is None:
            return False
        if row_id != target_entity_id:
            return False
        return (
            len(parts) == 2
            and parts[1] in model_cls.model_fields
            and parts[1] not in {ENTITY_ID_FIELDS[model_cls], "positions", "links"}
        )
    if target_entity_id is not None:
        return False
    if field_key in {"professional_summary", "interests"}:
        return True
    if where == "personal_info":
        if len(parts) == 2:
            return parts[1] in PersonalInfo.model_fields
        if len(parts) == 3 and parts[1] == "location":
            return parts[2] in Location.model_fields
        return False
    if where == "application_profile" and len(parts) == 2:
        return parts[1] in ApplicationProfile.model_fields
    return False


def _flat(text: str) -> str:
    return " ".join(text.casefold().split())


# Fields read from résumé lines; each row is dropped with its identifying field, the others are blanked.
_NAMING = {"company", "title", "name", "institution"}
_READ = ("location", "description", "tech_stack", "program", "credential", "issuer", "highlights", "technologies")


class _Support:
    def __init__(self, candidate: Candidate, approved: str, held_back: Sequence[str]) -> None:
        self.candidate, self.approved = candidate, _flat(approved)
        self.held_back = tuple(_flat(line) for line in held_back if len(line.strip()) > 3)
        self.gone: set[str] = set()

    def ok(self, value: object, typed: bool) -> bool:
        if isinstance(value, BaseModel):
            return all(self.ok(v, typed) for v in value.__dict__.values() if isinstance(v, str | BaseModel))
        if not isinstance(value, str) or not value.strip():
            return True
        text = _flat(value)
        if not typed:
            return text in self.approved
        word = re.compile(rf"(?<!\w){re.escape(text)}(?!\w)")
        return not any(word.search(line) or line in text for line in self.held_back)

    def row(self, row: Any, inherited: bool = False) -> Any:
        typed = inherited or entity_id(row) in self.candidate.typed_ids
        updates: dict[str, Any] = {}
        for name, value in row.__dict__.items():
            if name in _NAMING and not self.ok(value, typed):
                self.gone.add(entity_id(row))
                return None
            if name in _READ:
                if isinstance(value, list):
                    updates[name] = [item for item in value if self.ok(item, typed)]
                elif not self.ok(value, typed):
                    updates[name] = None
            elif name == "positions":
                updates[name] = [kept for p in value if (kept := self.row(p, typed)) is not None]
            elif name == "links":
                updates[name] = [link for link in value if self.ok(link.url, typed)]
        return row.model_copy(update=updates)

    def prune(self) -> Candidate:
        found = self.candidate
        update: dict[str, Any] = {
            field: [kept for row in getattr(found, field) if (kept := self.row(row)) is not None]
            for field in ("employment", "projects", "skills", "education", "credentials", "languages")
        }
        valid = {entity_id(r) for f in ("projects", "education", "credentials") for r in update[f]}
        valid |= {p.position_id for e in update["employment"] for p in e.positions}
        update["skills"] = [
            s.model_copy(update={f: [i for i in getattr(s, f) if i in valid] for f in SKILL_REF_FIELDS})
            for s in update["skills"]
        ]
        update["links"] = [link for link in found.links if self.ok(link.url, entity_id(link) in found.typed_ids)]
        update["interests"] = [i for i in found.interests if self.ok(i, False)]
        if not self.ok(found.professional_summary, False):
            update["professional_summary"] = None
        dropped = tuple(f":{i}." for i in self.gone)
        for field in ("confirmed_fields", "cleared_fields"):
            update[field] = frozenset(k for k in getattr(found, field) if not any(d in k for d in dropped))
        return found.model_copy(update=update)
