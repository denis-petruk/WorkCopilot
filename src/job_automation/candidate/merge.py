"""Reconcile extracted evidence and apply authoritative human edits."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import TypeVar, cast

from pydantic import BaseModel, ValidationError

from job_automation.candidate.dates import PartialDate
from job_automation.candidate.extraction import match_text
from job_automation.candidate.intake_contracts import IntakeReviewState, MergeResult, ReviewPatchCommand
from job_automation.candidate.models import (
    ENTITY_COLLECTIONS,
    ENTITY_ID_FIELDS,
    ENTITY_KINDS,
    SKILL_REF_FIELDS,
    AmbiguousEntity,
    Candidate,
    ConflictValue,
    Education,
    Employment,
    EntityKind,
    EntityRef,
    IntakeGap,
    Link,
    Location,
    MergeAmbiguity,
    MergeConflict,
    Position,
    Project,
    ReviewReadinessSnapshot,
    ValueType,
    entity_id,
    is_valid_editable_field_key,
)
from job_automation.shared.errors import CandidateInvariantError, StaleRevisionError
from job_automation.shared.ids import stable_id
from job_automation.skills.models import CandidateSkill

_Model = TypeVar("_Model", bound=BaseModel)
_PRESERVED_GAP_REASONS = frozenset({
    "misplaced_prose_recovered",
    "date_consistency_requires_review",
    "unsupported_url_dropped",
    "sensitive_content_requires_local_review",
})


def _gap(field: str, reason: str, *, blocking: bool = False, detail: str | None = None) -> IntakeGap:
    return IntakeGap(
        gap_id=stable_id("gap", field, reason),
        field_key=field,
        reason=reason,
        blocking=blocking,
        detail=detail,
    )


def is_preserved_gap(gap: IntakeGap) -> bool:
    """A gap produced by extraction recovery or v1 retirement is not recomputed from facts."""
    return gap.reason.startswith("legacy_field_retired:") or gap.reason in _PRESERVED_GAP_REASONS


def compute_intake_gaps(
    candidate: Candidate,
    *,
    sensitivity_flags: tuple[str, ...] = (),
    empty_collection_notices: Sequence[str] = (),
    extra_gaps: Sequence[IntakeGap] = (),
) -> list[IntakeGap]:
    result = [_gap(field, "required_fact_missing", blocking=True) for field in candidate.missing_required_fields()]
    facts = candidate.personal_info
    for key in ("email", "phone_number", "date_of_birth"):
        if getattr(facts, key) is None and f"personal_info.{key}" not in candidate.confirmed_fields:
            result.append(_gap(f"personal_info.{key}", "local_fact_missing"))
    for kind, _, row in candidate.entities():
        if isinstance(row, Position | Project):
            if row.start_date is None:
                result.append(_gap(f"{kind}:{entity_id(row)}.start_date", "date_precision_unknown"))
            if row.end_date is None and row.is_current is not True:
                result.append(_gap(f"{kind}:{entity_id(row)}.end_date", "date_precision_unknown"))
        elif isinstance(row, Education):
            if row.start_date is None:
                result.append(_gap(f"{kind}:{entity_id(row)}.start_date", "date_precision_unknown"))
            if row.end_date is None:
                result.append(_gap(f"{kind}:{entity_id(row)}.end_date", "date_precision_unknown"))
    if sensitivity_flags:
        result.append(_gap("resume", "sensitive_content_requires_local_review"))
    result.extend(_gap(field, "explicit_empty_kept_existing") for field in sorted(set(empty_collection_notices)))
    gaps: dict[str, IntakeGap] = {}
    for gap in (*result, *extra_gaps):
        gaps.setdefault(gap.gap_id, gap)
    return list(gaps.values())


def build_review_readiness_snapshot(candidate: Candidate, review: IntakeReviewState | None) -> ReviewReadinessSnapshot:
    return ReviewReadinessSnapshot(
        base_revision=review.base_revision if review else candidate.revision,
        upfront_facts_reviewed=review.upfront_facts_reviewed if review else False,
        pending_blocking_gap_count=sum(gap.blocking for gap in review.gaps) if review else 0,
        pending_ambiguity_count=sum(item.resolution_status == "pending" for item in review.ambiguities)
        if review
        else 0,
        pending_conflict_count=sum(item.resolution_status == "pending" for item in review.conflicts) if review else 0,
    )


def _match_key(row: AmbiguousEntity) -> tuple[str, ...]:
    if isinstance(row, Employment):
        return (match_text(row.company),)
    if isinstance(row, Position):
        return match_text(row.title), row.start_date or "unknown"
    if isinstance(row, Project):
        return match_text(row.name), row.start_date or "unknown"
    if isinstance(row, Education):
        return match_text(row.institution), match_text(row.credential or ""), match_text(row.program or "")
    if isinstance(row, Link):
        return (row.url.strip(),)
    return (match_text(row.name),)


def _possibly_same(old: AmbiguousEntity, new: AmbiguousEntity) -> bool:
    if isinstance(old, Position) and isinstance(new, Position):
        return match_text(old.title) == match_text(new.title)
    return isinstance(old, Project) and isinstance(new, Project) and match_text(old.name) == match_text(new.name)


def _tombstone(row: AmbiguousEntity, parent: AmbiguousEntity | None) -> str:
    prefix = f"{ENTITY_KINDS[type(row)]}:"
    return prefix + "::".join((*(_match_key(parent) if parent else ()), *_match_key(row)))


def _type_of(value: object) -> ValueType:
    if isinstance(value, str):
        return "string"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, Location):
        return "location"
    if isinstance(value, list):
        return "string_list"
    raise CandidateInvariantError("review:unsupported_conflict_type")


def _normalize_current_pair(model: BaseModel, updates: dict[str, object]) -> dict[str, object]:
    """Derive the paired flag so an explicit ``end_date``/``is_current`` edit stays consistent."""
    if not isinstance(model, Position | Project):
        return updates
    if updates.get("is_current") is True:
        updates["end_date"] = None
    elif "end_date" in updates and "is_current" not in updates:
        updates["is_current"] = updates["end_date"] is None
    return updates


def _entity_snapshot(row: AmbiguousEntity) -> dict[str, object]:
    excluded = {ENTITY_ID_FIELDS[type(row)], "position_id", *SKILL_REF_FIELDS}
    data = cast(dict[str, object], row.model_dump(exclude_unset=True, exclude=excluded))
    if isinstance(row, Employment) and "positions" in data:
        data["positions"] = [_entity_snapshot(position) for position in row.positions]
    elif isinstance(row, Project) and "links" in data:
        data["links"] = [_entity_snapshot(link) for link in row.links]
    return data


class _Editor:
    """Manage stable paths while an edit or re-extraction is assembled."""

    def __init__(self, candidate: Candidate, review: IntakeReviewState | None) -> None:
        self.candidate = candidate
        self.confirmed = set(candidate.confirmed_fields)
        self.cleared = set(candidate.cleared_fields)
        self.deleted = set(candidate.deleted_entity_keys)
        self.notices: set[str] = set()
        self.conflicts = {item.conflict_id: item for item in review.conflicts} if review else {}
        self.ambiguities = {item.ambiguity_id: item for item in review.ambiguities} if review else {}
        self.baseline_ids = {entity_id(row) for _, _, row in candidate.entities()}
        self.claimed_targets: set[str] = set()
        self.key_occurrences: dict[tuple[object, ...], int] = {}
        self.reconciled_ids: dict[str, str | None] = {}
        self.pending_position_matches: dict[str, str] = {}

    def find(self, row_id: str | None) -> EntityRef | None:
        if row_id is None:
            return None
        return next((row for row in self.candidate.entities() if entity_id(row[2]) == row_id), None)

    def rows(self, kind: EntityKind, parent_id: str | None) -> list[AmbiguousEntity]:
        if parent_id is None and kind in ENTITY_COLLECTIONS:
            rows: list[AmbiguousEntity] = getattr(self.candidate, ENTITY_COLLECTIONS[kind])
            return rows
        found = self.find(parent_id)
        if found is not None:
            if kind == "position" and isinstance(found[2], Employment):
                return list(found[2].positions)
            if kind == "link" and isinstance(found[2], Project):
                return list(found[2].links)
        raise CandidateInvariantError("review:invalid_parent_entity")

    def replace_rows(self, kind: EntityKind, parent_id: str | None, rows: list[AmbiguousEntity]) -> None:
        if parent_id is None:
            self.candidate = self.candidate.model_copy(update={ENTITY_COLLECTIONS[kind]: rows})
            return
        found = self.find(parent_id)
        if found is None:
            raise CandidateInvariantError("review:invalid_parent_entity")
        parent_kind, grandparent_id, parent = found
        updated_parent = parent.model_copy(update={"positions" if kind == "position" else "links": rows})
        self.put(parent_kind, grandparent_id, updated_parent)

    def put(self, kind: EntityKind, parent_id: str | None, row: AmbiguousEntity) -> None:
        rows = list(self.rows(kind, parent_id))
        for index, current in enumerate(rows):
            if entity_id(current) == entity_id(row):
                rows[index] = row
                break
        else:
            rows.append(row)
        self.replace_rows(kind, parent_id, rows)

    def set_path(self, key: str, value: object, *, clear: bool = False) -> None:
        parts = key.split(".")
        where = parts[0]
        if ":" in where:
            found = self.find(where.split(":", maxsplit=1)[1])
            if found is None or where != f"{found[0]}:{entity_id(found[2])}":
                raise CandidateInvariantError("review:entity_not_found")
            kind, parent_id, row = found
            if len(parts) != 2 or parts[1] in {ENTITY_ID_FIELDS[type(row)], "positions", "links"}:
                raise CandidateInvariantError("review:unsupported_field")
            self.put(kind, parent_id, self._set_field(row, parts[1], value, clear=clear))
        elif where in ("personal_info", "application_profile") and len(parts) == 2:
            model: BaseModel = getattr(self.candidate, where)
            if where == "personal_info" and parts[1] == "date_of_birth" and not clear:
                raise CandidateInvariantError("review:birth_date_requires_upfront")
            self.candidate = self.candidate.model_copy(
                update={where: self._set_field(model, parts[1], value, clear=clear)},
            )
        elif where == "personal_info" and parts[:2] == ["personal_info", "location"] and len(parts) == 3:
            location = self.candidate.personal_info.location or Location()
            info = self.candidate.personal_info.model_copy(
                update={"location": self._set_field(location, parts[2], value, clear=clear)},
            )
            self.candidate = self.candidate.model_copy(update={"personal_info": info})
            if not clear:
                self.cleared.discard("personal_info.location")
        elif key == "interests":
            raw_items: object = [] if clear or value is None else value
            if not isinstance(raw_items, list):
                raise CandidateInvariantError("review:invalid_field_value")
            candidates = cast(list[object], raw_items)
            if not all(isinstance(item, str) for item in candidates):
                raise CandidateInvariantError("review:invalid_field_value")
            self.candidate = self.candidate.model_copy(
                update={"interests": [item.strip() for item in candidates if isinstance(item, str) and item.strip()]}
            )
        elif key == "professional_summary" and (isinstance(value, str) or value is None):
            self.candidate = self.candidate.model_copy(update={key: value})
        else:
            raise CandidateInvariantError("review:unsupported_field")
        self.confirmed.add(key)
        if clear or value is None:
            self.cleared.add(key)
        else:
            self.cleared.discard(key)

    @staticmethod
    def _set_field(model: _Model, field: str, value: object, *, clear: bool) -> _Model:
        fields = type(model).model_fields
        if field not in fields:
            raise CandidateInvariantError("review:unsupported_field")
        if clear and isinstance(getattr(model, field), list):
            value = []
        data = {name: getattr(model, name) for name in fields}
        data.update(_normalize_current_pair(model, {field: value}))
        try:
            return type(model).model_validate(data)
        except (ValidationError, CandidateInvariantError):
            raise CandidateInvariantError("review:invalid_field_value") from None

    def merge_model(
        self,
        old: BaseModel,
        new: BaseModel,
        prefix: str,
        *,
        exclude: frozenset[str] | set[str] = frozenset(),
        row_id: str | None = None,
    ) -> BaseModel:
        updates: dict[str, object] = {}
        for field in sorted(new.model_fields_set - exclude):
            key = f"{prefix}.{field}" if prefix else field
            previous: object = getattr(old, field)
            value: object = getattr(new, field)
            if (
                key in self.cleared
                or value is None
                or value == ""
                or (isinstance(value, PartialDate) and value.kind == "unknown")
            ):
                continue
            if isinstance(previous, BaseModel) and isinstance(value, BaseModel) and not isinstance(value, PartialDate):
                value = self.merge_model(previous, value, key)
            if value == previous:
                continue
            if value == [] and previous:
                if key in self.confirmed or any(path.startswith(key + ":") for path in self.confirmed):
                    self.notices.add(key)
                continue
            if key in self.confirmed and previous is not None:
                self._record_conflict(key, previous, value, row_id)
                continue
            updates[field] = value
        updates = self._reconcile_current(old, prefix, updates, row_id)
        if not updates:
            return old
        data = {name: getattr(old, name) for name in type(old).model_fields}
        try:
            return type(old).model_validate({**data, **updates})
        except (ValidationError, CandidateInvariantError):
            raise CandidateInvariantError("candidate:invalid_merge") from None

    def _record_conflict(
        self, key: str, previous: object, value: object, row_id: str | None,
    ) -> None:
        conflict_id = stable_id("conflict", key)
        sample = previous if value is None else value
        item = MergeConflict(
            conflict_id=conflict_id,
            target_entity_id=row_id,
            field_key=key,
            value_type="string" if sample is None else _type_of(sample),
            existing_value=cast(ConflictValue, previous),
            incoming_value=cast(ConflictValue, value),
        )
        existing = self.conflicts.get(conflict_id)
        if (
            existing is None
            or existing.resolution_status == "pending"
            or existing.incoming_value != item.incoming_value
            or existing.existing_value != item.existing_value
        ):
            self.conflicts[conflict_id] = item

    def _reconcile_current(
        self, old: BaseModel, prefix: str, updates: dict[str, object], row_id: str | None,
    ) -> dict[str, object]:
        """Keep ``end_date`` and ``is_current`` consistent when only one side moves."""
        if not isinstance(old, Position | Project):
            return updates
        end_key, current_key = f"{prefix}.end_date", f"{prefix}.is_current"
        if updates.get("is_current") is True and updates.get("end_date", old.end_date) is not None:
            if end_key in self.confirmed:
                updates.pop("is_current")
                self._record_conflict(end_key, old.end_date, None, row_id)
                return updates
        elif updates.get("end_date") is not None and old.is_current is True and current_key in self.confirmed:
            incoming_end = updates.pop("end_date")
            if not any(
                item.field_key == current_key and item.resolution_status == "pending"
                for item in self.conflicts.values()
            ):
                self._record_conflict(current_key, old.is_current, False, row_id)
            self._record_conflict(end_key, old.end_date, incoming_end, row_id)
            return updates
        return _normalize_current_pair(old, updates)

    def merge_interests(self, incoming: Candidate) -> None:
        if "interests" not in incoming.model_fields_set:
            return
        proposed = list(incoming.interests)
        current = list(self.candidate.interests)
        if not proposed:
            if current and "interests" in self.confirmed:
                self.notices.add("interests")
            return
        if proposed == current or "interests" in self.cleared:
            return
        if "interests" in self.confirmed:
            self._record_conflict("interests", current, proposed, None)
            return
        self.candidate = self.candidate.model_copy(update={"interests": proposed})

    def reconcile(
        self,
        kind: EntityKind,
        row: AmbiguousEntity,
        parent_id: str | None,
        *,
        incoming: Candidate,
    ) -> str | None:
        incoming_id = entity_id(row)
        found_parent = self.find(parent_id)
        parent = found_parent[2] if found_parent else None
        key = _match_key(row)
        if _tombstone(row, parent) in self.deleted:
            self.reconciled_ids[incoming_id] = None
            return None
        project_position = row.position_id if isinstance(row, Project) else None
        if project_position is not None:
            row = row.model_copy(update={"position_id": self.reconciled_ids.get(project_position)})
        if isinstance(row, CandidateSkill):
            skill_updates = {
                field: list(
                    dict.fromkeys(
                        resolved
                        for key_id in getattr(row, field)
                        if (resolved := self.reconciled_ids.get(key_id))
                    )
                )
                for field in SKILL_REF_FIELDS
                if field in row.model_fields_set
            }
            if skill_updates:
                row = row.model_copy(update=skill_updates)
        current = [item for item in self.rows(kind, parent_id) if entity_id(item) in self.baseline_ids]
        matches = [item for item in current if _match_key(item) == key]
        possible = [] if matches else [item for item in current if _possibly_same(item, row)]
        claimed_conflict = len(matches) == 1 and entity_id(matches[0]) in self.claimed_targets
        if len(matches) > 1 or possible or claimed_conflict:
            occurrence_key = (kind, parent_id or "", *key)
            occurrence = self.key_occurrences.get(occurrence_key, 0)
            self.key_occurrences[occurrence_key] = occurrence + 1
            ambiguity_id = (
                stable_id("ambiguity", kind, parent_id or "", *key)
                if occurrence == 0
                else stable_id("ambiguity", kind, parent_id or "", *key, str(occurrence))
            )
            skills = tuple(
                skill.name
                for skill in incoming.skills
                if any(incoming_id in getattr(skill, field) for field in SKILL_REF_FIELDS)
            )
            candidate_ids = [entity_id(item) for item in (matches or possible)]
            existing_amb = self.ambiguities.get(ambiguity_id)
            same_replay = (
                existing_amb is not None
                and existing_amb.entity_kind == kind
                and existing_amb.parent_entity_id == parent_id
                and existing_amb.candidate_entity_ids == candidate_ids
                and existing_amb.linked_skill_names == skills
                and _entity_snapshot(existing_amb.incoming_entity) == _entity_snapshot(row)
            )
            if same_replay and existing_amb is not None:
                preserved_id = entity_id(existing_amb.incoming_entity)
                if existing_amb.resolution_status == "discarded":
                    self.reconciled_ids[incoming_id] = None
                    return None
                if existing_amb.resolution_status in ("merged_into_existing", "created_new"):
                    resolved_id = existing_amb.resolved_target_id
                    if resolved_id is not None and self.find(resolved_id) is not None:
                        self.reconciled_ids[incoming_id] = resolved_id
                        self.claimed_targets.add(resolved_id)
                        return resolved_id
                    self.reconciled_ids[incoming_id] = None
                    return None
                if kind == "position":
                    self.pending_position_matches[incoming_id] = ambiguity_id
                if project_position is not None and project_position in self.pending_position_matches:
                    self.link_pending_project(self.pending_position_matches[project_position], preserved_id)
                self.reconciled_ids[incoming_id] = None
                return None

            self.ambiguities[ambiguity_id] = MergeAmbiguity(
                ambiguity_id=ambiguity_id,
                entity_kind=kind,
                parent_entity_id=parent_id,
                candidate_entity_ids=candidate_ids,
                incoming_entity=row,
                linked_skill_names=skills,
            )
            if kind == "position":
                self.pending_position_matches[incoming_id] = ambiguity_id
            if project_position is not None and project_position in self.pending_position_matches:
                self.link_pending_project(self.pending_position_matches[project_position], incoming_id)
            self.reconciled_ids[incoming_id] = None
            return None

        occurrence_key = (kind, parent_id or "", *key)
        self.key_occurrences[occurrence_key] = self.key_occurrences.get(occurrence_key, 0) + 1

        children: Sequence[AmbiguousEntity]
        child_kind: EntityKind
        if isinstance(row, Employment):
            children, child_kind, child_field = row.positions, "position", "positions"
        elif isinstance(row, Project):
            children, child_kind, child_field = row.links, "link", "links"
        else:
            children, child_kind, child_field = (), "link", ""
        if isinstance(row, CandidateSkill) and matches:
            previous_skill = matches[0]
            updates = {
                field: list(dict.fromkeys((*getattr(previous_skill, field), *getattr(row, field))))
                for field in SKILL_REF_FIELDS
                if field in row.model_fields_set
            }
            if updates:
                row = row.model_copy(update=updates)
        if matches:
            old = matches[0]
            target = entity_id(old)
            self.claimed_targets.add(target)
            reconciled = self.merge_model(
                old,
                row,
                f"{kind}:{target}",
                exclude={ENTITY_ID_FIELDS[type(row)], "positions", "links"},
                row_id=target,
            )
            updated = cast(AmbiguousEntity, reconciled)
        else:
            updated = row.model_copy(update={child_field: []}) if child_field else row
            target = incoming_id
        self.put(kind, parent_id, updated)
        self.reconciled_ids[incoming_id] = target
        if project_position is not None and project_position in self.pending_position_matches:
            self.link_pending_project(self.pending_position_matches[project_position], target)
        if child_field and not children and child_field in row.model_fields_set:
            if self.rows(child_kind, target) and any(
                path.startswith(f"{child_kind}:{entity_id(item)}.")
                for item in self.rows(child_kind, target)
                for path in self.confirmed
            ):
                self.notices.add(f"{kind}:{target}.{child_field}")
        for child in children:
            self.reconcile(child_kind, child, target, incoming=incoming)
        return target

    def link_pending_project(self, ambiguity_id: str, project_id: str) -> None:
        ambiguity = self.ambiguities[ambiguity_id]
        ids = tuple(dict.fromkeys((*ambiguity.linked_project_ids, project_id)))
        self.ambiguities[ambiguity_id] = ambiguity.model_copy(update={"linked_project_ids": ids})

    def delete(self, row_id: str) -> None:
        found = self.find(row_id)
        if found is None:
            raise CandidateInvariantError("review:entity_not_found")
        kind, parent_id, row = found
        found_parent = self.find(parent_id)
        self.deleted.add(_tombstone(row, found_parent[2] if found_parent else None))
        removed = {(kind, row_id)}
        if isinstance(row, Employment):
            removed.update(("position", item.position_id) for item in row.positions)
        if isinstance(row, Project):
            removed.update(("link", item.link_id) for item in row.links)
        prefixes = tuple(f"{kind}:{entity}." for kind, entity in removed)
        self.confirmed = {key for key in self.confirmed if not key.startswith(prefixes)}
        self.cleared = {key for key in self.cleared if not key.startswith(prefixes)}
        self.replace_rows(kind, parent_id, [item for item in self.rows(kind, parent_id) if entity_id(item) != row_id])
        removed_ids = {entity for _, entity in removed}
        for skill in self.candidate.skills:
            updated = skill.model_copy(
                update={
                    field: [item for item in getattr(skill, field) if item not in removed_ids]
                    for field in SKILL_REF_FIELDS
                }
            )
            self.put("skill", None, updated)
        for project in self.candidate.projects:
            if project.position_id in removed_ids:
                self.put("project", None, project.model_copy(update={"position_id": None}))
        self.conflicts = {key: item for key, item in self.conflicts.items() if item.target_entity_id not in removed_ids}
        kept_ambiguities: list[tuple[str, MergeAmbiguity, list[str]]] = []
        dropped_project_ids: set[str] = set()
        for key, item in self.ambiguities.items():
            remaining_candidates = [entity for entity in item.candidate_entity_ids if entity not in removed_ids]
            if (
                item.parent_entity_id in removed_ids
                or item.resolved_target_id in removed_ids
                or (item.resolution_status == "pending" and not remaining_candidates)
            ):
                if item.entity_kind == "project":
                    dropped_project_ids.add(entity_id(item.incoming_entity))
                continue
            kept_ambiguities.append((key, item, remaining_candidates))

        excluded_project_ids = removed_ids | dropped_project_ids
        updated_ambiguities: dict[str, MergeAmbiguity] = {}
        for key, item, remaining_candidates in kept_ambiguities:
            incoming_entity = item.incoming_entity
            if item.resolution_status == "pending":
                if isinstance(incoming_entity, Project) and incoming_entity.position_id in removed_ids:
                    incoming_entity = Project.model_validate(
                        {**incoming_entity.model_dump(exclude_unset=True), "position_id": None}
                    )
                elif isinstance(incoming_entity, CandidateSkill):
                    skill_updates = {
                        field: [ref for ref in getattr(incoming_entity, field) if ref not in removed_ids]
                        for field in SKILL_REF_FIELDS
                        if field in incoming_entity.model_fields_set
                        and any(ref in removed_ids for ref in getattr(incoming_entity, field))
                    }
                    if skill_updates:
                        incoming_entity = CandidateSkill.model_validate(
                            {**incoming_entity.model_dump(exclude_unset=True), **skill_updates}
                        )
            updated_ambiguity = item.model_copy(
                update={
                    "candidate_entity_ids": remaining_candidates,
                    "linked_project_ids": tuple(
                        pid for pid in item.linked_project_ids if pid not in excluded_project_ids
                    ),
                    "incoming_entity": incoming_entity,
                }
            )
            updated_ambiguities[key] = MergeAmbiguity.model_validate(updated_ambiguity.model_dump(exclude_unset=True))
        self.ambiguities = updated_ambiguities
        if kind == "employment" and not self.candidate.employment:
            self.confirmed.add("employment")

    def human_upsert(
        self,
        row: AmbiguousEntity,
        parent_id: str | None,
        *,
        keep_unknown: bool = False,
    ) -> None:
        kind, row_id = ENTITY_KINDS[type(row)], entity_id(row)
        found = self.find(row_id)
        children: Sequence[AmbiguousEntity] = (
            row.positions if isinstance(row, Employment) else row.links if isinstance(row, Project) else ()
        )
        supplied = row.model_fields_set - {ENTITY_ID_FIELDS[type(row)], "positions", "links"}
        if found:
            if found[:2] != (kind, parent_id):
                raise CandidateInvariantError("review:entity_parent_is_immutable")
            existing_row = found[2]
            updates: dict[str, object] = {}
            for field in supplied:
                value: object = getattr(row, field)
                if keep_unknown and (value is None or (isinstance(value, PartialDate) and value.kind == "unknown")):
                    continue
                if keep_unknown and isinstance(existing_row, CandidateSkill) and field in SKILL_REF_FIELDS:
                    incoming_ids = cast(list[str], value)
                    if not incoming_ids:
                        continue
                    value = list(dict.fromkeys((*getattr(existing_row, field), *incoming_ids)))
                updates[field] = value
            updates = _normalize_current_pair(existing_row, updates)
            if updates:
                data = {name: getattr(existing_row, name) for name in type(existing_row).model_fields}
                try:
                    updated_row = type(existing_row).model_validate({**data, **updates})
                except (ValidationError, CandidateInvariantError):
                    raise CandidateInvariantError("review:invalid_field_value") from None
                self.put(kind, parent_id, updated_row)
            else:
                updated_row = existing_row
            for field, value in updates.items():
                key = f"{kind}:{row_id}.{field}"
                self.confirmed.add(key)
                if value is None:
                    self.cleared.add(key)
                else:
                    self.cleared.discard(key)
            row = updated_row
        else:
            if isinstance(row, (Employment, Project)):
                row = row.model_copy(update={"positions" if isinstance(row, Employment) else "links": []})
            self.put(kind, parent_id, row)
            for field in supplied:
                value = getattr(row, field)
                key = f"{kind}:{row_id}.{field}"
                if value is None:
                    if not keep_unknown:
                        self.confirmed.add(key)
                        self.cleared.add(key)
                elif value != "" and value != [] and not (isinstance(value, PartialDate) and value.kind == "unknown"):
                    self.confirmed.add(key)
                    self.cleared.discard(key)
        for child in children:
            if keep_unknown:
                existing = next(
                    (
                        known
                        for known in self.rows(ENTITY_KINDS[type(child)], row_id)
                        if _match_key(known) == _match_key(child)
                    ),
                    None,
                )
                if existing is not None:
                    child = child.model_copy(update={ENTITY_ID_FIELDS[type(child)]: entity_id(existing)})
            self.human_upsert(child, row_id, keep_unknown=keep_unknown)
        parent = self.find(parent_id)
        self.deleted.discard(_tombstone(row, parent[2] if parent else None))

    def finish(self) -> Candidate:
        data = {name: getattr(self.candidate, name) for name in Candidate.model_fields}
        data.update(
            confirmed_fields=frozenset(self.confirmed),
            cleared_fields=frozenset(self.cleared),
            deleted_entity_keys=frozenset(self.deleted),
        )
        return Candidate.model_validate(data)


def _reconcile_extraction_gaps(
    extraction_gaps: Sequence[IntakeGap],
    editor: _Editor,
    candidate: Candidate,
) -> tuple[IntakeGap, ...]:
    live_entities = {entity_id(row): (kind, row) for kind, _, row in candidate.entities()}
    reconciled: list[IntakeGap] = []
    for gap in extraction_gaps:
        if ":" not in gap.field_key:
            reconciled.append(gap)
            continue
        where, _, field = gap.field_key.partition(".")
        kind, _, incoming_id = where.partition(":")
        target_id = editor.reconciled_ids.get(incoming_id)
        entry = live_entities.get(target_id) if target_id is not None else None
        if entry is not None and entry[0] == kind and field in type(entry[1]).model_fields:
            if target_id == incoming_id:
                reconciled.append(gap)
            else:
                new_key = f"{kind}:{target_id}.{field}"
                reconciled.append(
                    gap.model_copy(
                        update={"field_key": new_key, "gap_id": stable_id("gap", new_key, gap.reason)}
                    )
                )
            continue
        scoped_key = ENTITY_COLLECTIONS.get(cast(EntityKind, kind), "employment" if kind == "position" else "resume")
        reconciled.append(
            gap.model_copy(
                update={
                    "field_key": scoped_key,
                    "gap_id": stable_id("gap", scoped_key, field, gap.reason, gap.detail or ""),
                }
            )
        )
    return tuple(reconciled)


def merge_candidate(
    existing: Candidate | None,
    incoming: Candidate,
    *,
    sensitivity_flags: tuple[str, ...] = (),
    existing_review: IntakeReviewState | None = None,
    extraction_gaps: Sequence[IntakeGap] = (),
) -> MergeResult:
    baseline = existing or Candidate(candidate_id=incoming.candidate_id)
    editor = _Editor(baseline, existing_review)
    if "personal_info" in incoming.model_fields_set:
        current: BaseModel = editor.candidate.personal_info
        proposed: BaseModel = incoming.personal_info
        merged = editor.merge_model(current, proposed, "personal_info")
        editor.candidate = editor.candidate.model_copy(update={"personal_info": merged})
    editor.merge_interests(incoming)
    if "professional_summary" in incoming.model_fields_set:
        editor.candidate = cast(
            Candidate,
            editor.merge_model(
                editor.candidate,
                incoming,
                "",
                exclude=Candidate.model_fields.keys() - {"professional_summary"},
            ),
        )

    for kind, field in ENTITY_COLLECTIONS.items():
        if field not in incoming.model_fields_set:
            continue
        rows: list[AmbiguousEntity] = getattr(incoming, field)
        if not rows and any(
            path.startswith(f"{kind}:{entity_id(row)}.") for row in editor.rows(kind, None) for path in editor.confirmed
        ):
            editor.notices.add(field)
        for row in rows:
            editor.reconcile(kind, row, None, incoming=incoming)

    candidate = editor.finish()
    preserved = tuple(gap for gap in existing_review.gaps if is_preserved_gap(gap)) if existing_review else ()
    reconciled_gaps = _reconcile_extraction_gaps(extraction_gaps, editor, candidate)
    gaps = tuple(
        compute_intake_gaps(
            candidate,
            sensitivity_flags=sensitivity_flags,
            empty_collection_notices=tuple(editor.notices),
            extra_gaps=(*preserved, *reconciled_gaps),
        )
    )
    prior_gaps = {gap.gap_id for gap in existing_review.gaps} if existing_review else set()
    conflicts, ambiguities = tuple(editor.conflicts.values()), tuple(editor.ambiguities.values())
    has_delta = (
        candidate != baseline
        or any(gap.gap_id not in prior_gaps for gap in gaps)
        or conflicts != (existing_review.conflicts if existing_review else ())
        or ambiguities != (existing_review.ambiguities if existing_review else ())
    )
    if baseline.intake_status == "draft" or has_delta:
        candidate = candidate.model_copy(update={"intake_status": "in_review"})
    review = IntakeReviewState(
        base_revision=candidate.revision,
        upfront_facts_reviewed=bool(existing_review and existing_review.upfront_facts_reviewed),
        gaps=gaps,
        conflicts=conflicts,
        ambiguities=ambiguities,
    )
    return MergeResult(candidate, review, has_delta)


def apply_human_review_patch(
    candidate: Candidate,
    review: IntakeReviewState,
    patch: ReviewPatchCommand,
    *,
    now: datetime,
) -> tuple[Candidate, IntakeReviewState]:
    if candidate.candidate_id != patch.candidate_id or candidate.revision != patch.expected_revision:
        raise StaleRevisionError("candidate:stale_review_patch")
    acknowledged = set(patch.acknowledge_gap_ids)
    unknown = acknowledged - {gap.gap_id for gap in review.gaps}
    if unknown:
        raise CandidateInvariantError("review:unknown_gap_id")
    if any(gap.reason == "required_fact_missing" for gap in review.gaps if gap.gap_id in acknowledged):
        raise CandidateInvariantError("review:cannot_acknowledge_required_gap")
    editor = _Editor(candidate, review)
    for field in ("personal_info", "application_profile"):
        model: BaseModel | None = getattr(patch, field)
        if model is None:
            continue
        for name in model.model_fields_set:
            value: object = getattr(model, name)
            if isinstance(value, Location):
                for location_field in value.model_fields_set:
                    editor.set_path(f"{field}.{name}.{location_field}", getattr(value, location_field))
            else:
                editor.set_path(f"{field}.{name}", value)
    if "professional_summary" in patch.model_fields_set:
        editor.set_path("professional_summary", patch.professional_summary)
    if "interests" in patch.model_fields_set:
        editor.set_path("interests", patch.interests)
    for item in patch.upsert_entities:
        editor.human_upsert(item.entity, item.parent_entity_id)
    for row_id in patch.delete_entity_ids:
        editor.delete(row_id)
    for key in patch.clear_fields:
        editor.set_path(key, None, clear=True)

    for resolution in patch.conflict_resolutions:
        conflict = editor.conflicts.get(resolution.conflict_id)
        if conflict is None or conflict.resolution_status != "pending":
            raise CandidateInvariantError("review:conflict_not_pending")
        if resolution.action == "keep_confirmed":
            status = "kept_confirmed"
        elif resolution.action == "accept_incoming":
            editor.set_path(conflict.field_key, conflict.incoming_value)
            status = "accepted_incoming"
        else:
            if "custom_value" not in resolution.model_fields_set:
                raise CandidateInvariantError("review:custom_value_required")
            editor.set_path(conflict.field_key, resolution.custom_value)
            status = "custom_edited"
        editor.conflicts[conflict.conflict_id] = conflict.model_copy(
            update={
                "resolution_status": status,
                "resolved_at": now,
            }
        )
    for choice in patch.ambiguity_resolutions:
        ambiguity = editor.ambiguities.get(choice.ambiguity_id)
        if ambiguity is None or ambiguity.resolution_status != "pending":
            raise CandidateInvariantError("review:ambiguity_not_pending")
        row = ambiguity.incoming_entity
        target_id = choice.target_entity_id
        if choice.action == "discard":
            status = "discarded"
            target_id = None
        else:
            if choice.action == "merge_into_existing":
                if target_id not in ambiguity.candidate_entity_ids or editor.find(target_id) is None:
                    raise CandidateInvariantError("review:invalid_ambiguity_target")
                row = row.model_copy(update={ENTITY_ID_FIELDS[type(row)]: target_id})
                status = "merged_into_existing"
            else:
                target_id = entity_id(row)
                status = "created_new"
            editor.human_upsert(row, ambiguity.parent_entity_id, keep_unknown=True)
            if ambiguity.entity_kind in ("position", "project") and target_id:
                field = "position_ids" if ambiguity.entity_kind == "position" else "project_ids"
                for skill in editor.candidate.skills:
                    if match_text(skill.name) in {match_text(name) for name in ambiguity.linked_skill_names}:
                        ids: list[str] = getattr(skill, field)
                        editor.put(
                            "skill", None, skill.model_copy(update={field: list(dict.fromkeys((*ids, target_id)))})
                        )
        if ambiguity.entity_kind == "project" and target_id is not None:
            incoming_project_id = entity_id(ambiguity.incoming_entity)
            for pos_amb in editor.ambiguities.values():
                if (
                    pos_amb.entity_kind == "position"
                    and incoming_project_id in pos_amb.linked_project_ids
                    and pos_amb.resolution_status in ("merged_into_existing", "created_new")
                    and pos_amb.resolved_target_id is not None
                    and editor.find(pos_amb.resolved_target_id) is not None
                ):
                    editor.set_path(f"project:{target_id}.position_id", pos_amb.resolved_target_id)
        if ambiguity.entity_kind == "position" and target_id is not None:
            for project_id in ambiguity.linked_project_ids:
                project = editor.find(project_id)
                if project is not None and isinstance(project[2], Project):
                    editor.set_path(f"project:{project_id}.position_id", target_id)
                else:
                    for ref_id, pending in tuple(editor.ambiguities.items()):
                        if (
                            isinstance(pending.incoming_entity, Project)
                            and pending.incoming_entity.project_id == project_id
                        ):
                            if pending.resolution_status == "pending":
                                updated_project = Project.model_validate(
                                    {**pending.incoming_entity.model_dump(exclude_unset=True), "position_id": target_id}
                                )
                                editor.ambiguities[ref_id] = pending.model_copy(
                                    update={"incoming_entity": updated_project}
                                )
                            elif (
                                pending.resolution_status in ("merged_into_existing", "created_new")
                                and pending.resolved_target_id is not None
                                and editor.find(pending.resolved_target_id) is not None
                            ):
                                editor.set_path(f"project:{pending.resolved_target_id}.position_id", target_id)
        editor.ambiguities[ambiguity.ambiguity_id] = ambiguity.model_copy(
            update={
                "resolution_status": status,
                "resolved_target_id": target_id,
                "resolved_at": now,
            }
        )

    result = editor.finish()
    live_ids = {entity_id(row) for _, _, row in result.entities()}
    preserved = tuple(
        gap
        for gap in review.gaps
        if is_preserved_gap(gap)
        and gap.gap_id not in acknowledged
        and (
            ":" not in gap.field_key
            or gap.field_key.split(".", maxsplit=1)[0].split(":", maxsplit=1)[1] in live_ids
        )
    )
    gaps = tuple(
        gap for gap in compute_intake_gaps(result, extra_gaps=preserved) if gap.gap_id not in acknowledged
    )
    updated = review.model_copy(
        update={
            "gaps": gaps,
            "conflicts": tuple(editor.conflicts.values()),
            "ambiguities": tuple(editor.ambiguities.values()),
        }
    )
    readiness = build_review_readiness_snapshot(result, updated)
    if result.intake_status == "ready" and (
        readiness.pending_blocking_gap_count or readiness.pending_conflict_count or readiness.pending_ambiguity_count
    ):
        result = result.model_copy(update={"intake_status": "in_review"})
    return result, updated


def validate_review_state(candidate: Candidate, review: IntakeReviewState) -> None:
    entities = {entity_id(row): (kind, parent_id, row) for kind, parent_id, row in candidate.entities()}
    ambiguous_projects = {
        entity_id(item.incoming_entity)
        for item in review.ambiguities
        if item.entity_kind == "project"
    }
    for gap in review.gaps:
        if ":" in gap.field_key:
            where, _, field = gap.field_key.partition(".")
            kind, _, row_id = where.partition(":")
            entry = entities.get(row_id)
            if entry is None or entry[0] != kind or field not in type(entry[2]).model_fields:
                raise CandidateInvariantError("review:invalid_gap_reference")
        elif gap.field_key not in {"resume", *ENTITY_COLLECTIONS.values()} and not is_valid_editable_field_key(
            gap.field_key
        ):
            raise CandidateInvariantError("review:invalid_gap_field")
    for ambiguity in review.ambiguities:
        if ambiguity.parent_entity_id is not None:
            parent = entities.get(ambiguity.parent_entity_id)
            expected_parent = "employment" if ambiguity.entity_kind == "position" else "project"
            if parent is None or parent[0] != expected_parent:
                raise CandidateInvariantError("review:invalid_ambiguity_parent")
        if ambiguity.resolution_status == "pending":
            for target_id in ambiguity.candidate_entity_ids:
                target = entities.get(target_id)
                if (
                    target is None
                    or target[0] != ambiguity.entity_kind
                    or target[1] != ambiguity.parent_entity_id
                ):
                    raise CandidateInvariantError("review:invalid_ambiguity_target")
            if isinstance(ambiguity.incoming_entity, Project) and ambiguity.incoming_entity.position_id is not None:
                position = entities.get(ambiguity.incoming_entity.position_id)
                if position is None or position[0] != "position":
                    raise CandidateInvariantError("review:invalid_ambiguity_position")
            if isinstance(ambiguity.incoming_entity, CandidateSkill):
                for expected_kind, refs in (
                    ("position", ambiguity.incoming_entity.position_ids),
                    ("project", ambiguity.incoming_entity.project_ids),
                    ("education", ambiguity.incoming_entity.education_ids),
                    ("credential", ambiguity.incoming_entity.credential_ids),
                ):
                    if len(set(refs)) != len(refs) or any(
                        (entry := entities.get(ref_id)) is None or entry[0] != expected_kind for ref_id in refs
                    ):
                        raise CandidateInvariantError("review:invalid_ambiguity_skill_reference")
        for project_id in ambiguity.linked_project_ids:
            project = entities.get(project_id)
            if (project is None or project[0] != "project") and project_id not in ambiguous_projects:
                raise CandidateInvariantError("review:invalid_linked_project")
    for conflict in review.conflicts:
        if conflict.resolution_status == "pending" and conflict.target_entity_id is not None:
            target = entities.get(conflict.target_entity_id)
            if target is None or not conflict.field_key.startswith(f"{target[0]}:{conflict.target_entity_id}."):
                raise CandidateInvariantError("review:invalid_conflict_target")
