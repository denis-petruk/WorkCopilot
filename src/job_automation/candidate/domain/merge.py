"""Reconcile extracted evidence and apply authoritative human edits."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence, Set
from datetime import datetime
from itertools import chain
from typing import TypeVar, cast

from pydantic import BaseModel, ValidationError

from job_automation.candidate.domain.dates import PartialDate
from job_automation.candidate.domain.extraction import match_text
from job_automation.candidate.domain.intake import (
    ROLE_EVIDENCE_REVIEW,
    IntakeReviewState,
    MergeResult,
    ReviewPatchCommand,
)
from job_automation.candidate.domain.models import (
    ENTITY_COLLECTIONS,
    ENTITY_ID_FIELDS,
    ENTITY_KINDS,
    SKILL_REF_FIELDS,
    AmbiguityResolution,
    AmbiguousEntity,
    Candidate,
    ConflictResolution,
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
    intake_gap,
    is_valid_editable_field_key,
)
from job_automation.shared.errors import CandidateInvariantError, StaleRevisionError
from job_automation.shared.ids import stable_id
from job_automation.skills.domain.models import CandidateSkill

_Model = TypeVar("_Model", bound=BaseModel)
_PRESERVED_GAP_REASONS = frozenset({
    ROLE_EVIDENCE_REVIEW,
    "misplaced_prose_recovered",
    "date_consistency_requires_review",
    "unsupported_url_dropped",
    "sensitive_content_requires_local_review",
    "location_unparsed",
    "location_country_conflict",
})


def is_preserved_gap(gap: IntakeGap) -> bool:
    """A gap produced by extraction recovery or v1 retirement is not recomputed from facts."""
    return gap.reason.startswith("legacy_field_retired:") or gap.reason in _PRESERVED_GAP_REASONS


def _missing_local_facts(candidate: Candidate) -> list[str]:
    """Facts the résumé did not give and the owner has not answered."""
    facts = candidate.personal_info
    confirmed = candidate.confirmed_fields
    missing = [
        f"personal_info.{key}"
        for key in ("email", "phone_number", "date_of_birth")
        if getattr(facts, key) is None and f"personal_info.{key}" not in confirmed
    ]
    if not candidate.links and "links" not in confirmed:
        missing.append("links")
    for key in ("street", "postal_code", "city", "region"):
        value = getattr(facts.location, key) if facts.location is not None else None
        if value is None and f"personal_info.location.{key}" not in confirmed:
            missing.append(f"personal_info.location.{key}")
    return missing


def _unknown_dates(candidate: Candidate) -> list[str]:
    fields: list[str] = []
    for kind, _, row in candidate.entities():
        if not isinstance(row, (Position, Education)):
            continue
        if row.start_date is None:
            fields.append(f"{kind}:{entity_id(row)}.start_date")
        if row.end_date is None and not (isinstance(row, Position) and row.is_current is True):
            fields.append(f"{kind}:{entity_id(row)}.end_date")
    return fields


def compute_intake_gaps(
    candidate: Candidate,
    *,
    sensitivity_flags: tuple[str, ...] = (),
    empty_collection_notices: Sequence[str] = (),
    extra_gaps: Sequence[IntakeGap] = (),
) -> list[IntakeGap]:
    result = [
        intake_gap(field, "required_fact_missing", blocking=True) for field in candidate.missing_required_fields()
    ]
    result.extend(intake_gap(field, "local_fact_missing") for field in _missing_local_facts(candidate))
    result.extend(intake_gap(field, "date_precision_unknown") for field in _unknown_dates(candidate))
    if sensitivity_flags:
        result.append(intake_gap("resume", "sensitive_content_requires_local_review"))
    result.extend(intake_gap(field, "explicit_empty_kept_existing") for field in sorted(set(empty_collection_notices)))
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
        return (match_text(row.name),)
    if isinstance(row, Education):
        return match_text(row.institution), match_text(row.credential or ""), match_text(row.program or "")
    if isinstance(row, Link):
        return (row.url.strip(),)
    return (match_text(row.name),)


def _possibly_same(old: AmbiguousEntity, new: AmbiguousEntity) -> bool:
    if isinstance(old, Position) and isinstance(new, Position):
        return match_text(old.title) == match_text(new.title)
    return isinstance(old, Project) and isinstance(new, Project) and match_text(old.name) == match_text(new.name)


def tombstone_key(kind: EntityKind, key_parts: Sequence[str], parent_parts: Sequence[str] = ()) -> str:
    return f"{kind}:" + "::".join((*parent_parts, *key_parts))


def _tombstone(row: AmbiguousEntity, parent: AmbiguousEntity | None) -> str:
    return tombstone_key(ENTITY_KINDS[type(row)], _match_key(row), _match_key(parent) if parent else ())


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


def _union(*groups: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(chain(*groups)))


def _normalize_current_pair(model: BaseModel, updates: dict[str, object]) -> dict[str, object]:
    """Derive the paired flag so an explicit ``end_date``/``is_current`` edit stays consistent."""
    if not isinstance(model, Position):
        return updates
    if updates.get("is_current") is True:
        updates["end_date"] = None
    elif "end_date" in updates and "is_current" not in updates:
        updates["is_current"] = updates["end_date"] is None
    return updates


def _revalidated(model: _Model, updates: Mapping[str, object], code: str) -> _Model:
    """``model`` with ``updates``, validated again; a refused value raises ``code``."""
    data = {name: getattr(model, name) for name in type(model).model_fields}
    try:
        return type(model).model_validate({**data, **updates})
    except (ValidationError, CandidateInvariantError):
        raise CandidateInvariantError(code) from None


def _set_field(model: _Model, field: str, value: object, *, clear: bool) -> _Model:
    if field not in type(model).model_fields:
        raise CandidateInvariantError("review:unsupported_field")
    if clear and isinstance(getattr(model, field), list):
        value = []
    return _revalidated(model, _normalize_current_pair(model, {field: value}), "review:invalid_field_value")


def _children(row: AmbiguousEntity) -> tuple[EntityKind, str, Sequence[AmbiguousEntity]] | None:
    """The kind, field and rows nested in an entry."""
    if isinstance(row, Employment):
        return "position", "positions", row.positions
    if isinstance(row, Project):
        return "link", "links", row.links
    return None


def _without_children(row: AmbiguousEntity) -> AmbiguousEntity:
    return row.model_copy(update={nested[1]: []}) if (nested := _children(row)) else row


def _entity_snapshot(row: AmbiguousEntity) -> dict[str, object]:
    excluded = {ENTITY_ID_FIELDS[type(row)], *SKILL_REF_FIELDS}
    data = cast(dict[str, object], row.model_dump(exclude_unset=True, exclude=excluded))
    if (nested := _children(row)) and nested[1] in data:
        data[nested[1]] = [_entity_snapshot(child) for child in nested[2]]
    return data


def _is_unknown_date(value: object) -> bool:
    return isinstance(value, PartialDate) and value.kind == "unknown"


def _pruned_ambiguity(
    item: MergeAmbiguity, targets: list[str], removed_ids: set[str], excluded_project_ids: set[str],
) -> MergeAmbiguity:
    """The open question without its references to deleted entries."""
    incoming = item.incoming_entity
    if item.resolution_status == "pending" and isinstance(incoming, CandidateSkill):
        refs = {
            field: [ref for ref in getattr(incoming, field) if ref not in removed_ids]
            for field in SKILL_REF_FIELDS
            if field in incoming.model_fields_set and any(ref in removed_ids for ref in getattr(incoming, field))
        }
        if refs:
            incoming = CandidateSkill.model_validate({**incoming.model_dump(exclude_unset=True), **refs})
    updated = item.model_copy(
        update={
            "candidate_entity_ids": targets,
            "linked_project_ids": tuple(pid for pid in item.linked_project_ids if pid not in excluded_project_ids),
            "incoming_entity": incoming,
        }
    )
    return MergeAmbiguity.model_validate(updated.model_dump(exclude_unset=True))


def _is_one_value(model: BaseModel, prefix: str) -> bool:
    """A date or an entry's location is replaced whole; other nested models are merged field by field."""
    return isinstance(model, PartialDate) or (isinstance(model, Location) and ":" in prefix)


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

    def _update(self, **changes: object) -> None:
        self.candidate = self.candidate.model_copy(update=changes)

    def _mark(self, key: str, *, cleared: bool) -> None:
        """The owner decided this field: it is confirmed, and cleared when they emptied it."""
        self.confirmed.add(key)
        if cleared:
            self.cleared.add(key)
        else:
            self.cleared.discard(key)

    def replace_rows(self, kind: EntityKind, parent_id: str | None, rows: list[AmbiguousEntity]) -> None:
        if parent_id is None:
            self._update(**{ENTITY_COLLECTIONS[kind]: rows})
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
            self._set_entity_field(where, parts, value, clear=clear)
        elif where in ("personal_info", "application_profile") and len(parts) == 2:
            if where == "personal_info" and parts[1] == "date_of_birth" and not clear:
                raise CandidateInvariantError("review:birth_date_requires_upfront")
            model: BaseModel = getattr(self.candidate, where)
            self._update(**{where: _set_field(model, parts[1], value, clear=clear)})
        elif where == "personal_info" and parts[:2] == ["personal_info", "location"] and len(parts) == 3:
            location = self.candidate.personal_info.location or Location()
            info = self.candidate.personal_info.model_copy(
                update={"location": _set_field(location, parts[2], value, clear=clear)},
            )
            self._update(personal_info=info)
            if not clear:
                self.cleared.discard("personal_info.location")
        elif key == "interests":
            self._set_interests([] if clear or value is None else value)
        elif key == "professional_summary" and (isinstance(value, str) or value is None):
            self._update(professional_summary=value)
        else:
            raise CandidateInvariantError("review:unsupported_field")
        self._mark(key, cleared=clear or value is None)

    def _set_entity_field(self, where: str, parts: list[str], value: object, *, clear: bool) -> None:
        found = self.find(where.split(":", maxsplit=1)[1])
        if found is None or where != f"{found[0]}:{entity_id(found[2])}":
            raise CandidateInvariantError("review:entity_not_found")
        kind, parent_id, row = found
        if len(parts) != 2 or parts[1] in {ENTITY_ID_FIELDS[type(row)], "positions", "links"}:
            raise CandidateInvariantError("review:unsupported_field")
        self.put(kind, parent_id, _set_field(row, parts[1], value, clear=clear))

    def _set_interests(self, items: object) -> None:
        if not isinstance(items, list) or not all(isinstance(item, str) for item in cast(list[object], items)):
            raise CandidateInvariantError("review:invalid_field_value")
        self._update(interests=[item.strip() for item in cast(list[str], items) if item.strip()])

    def merge_model(
        self,
        old: _Model,
        new: BaseModel,
        prefix: str,
        *,
        exclude: Set[str] = frozenset(),
        row_id: str | None = None,
    ) -> _Model:
        """``old`` with what the new extraction says, except what the owner confirmed or cleared."""
        updates: dict[str, object] = {}
        for field in sorted(new.model_fields_set - exclude):
            key = f"{prefix}.{field}" if prefix else field
            previous: object = getattr(old, field)
            value: object = getattr(new, field)
            if key in self.cleared or value is None or value == "" or _is_unknown_date(value):
                continue
            if isinstance(previous, BaseModel) and isinstance(value, BaseModel) and not _is_one_value(value, prefix):
                value = self.merge_model(previous, value, key)
            if value == previous:
                continue
            if value == [] and previous:
                self._note_kept(key)
                continue
            if key in self.confirmed and previous is not None:
                self._record_conflict(key, previous, value, row_id)
                continue
            updates[field] = value
        updates = self._reconcile_current(old, prefix, updates, row_id)
        return _revalidated(old, updates, "candidate:invalid_merge") if updates else old

    def _note_kept(self, key: str) -> None:
        """An emptied list is ignored; say so when the owner had confirmed something in it."""
        if key in self.confirmed or any(path.startswith(key + ":") for path in self.confirmed):
            self.notices.add(key)

    def _record_conflict(
        self, key: str, previous: object, value: object, row_id: str | None,
    ) -> None:
        conflict_id = stable_id("conflict", key)
        if key.startswith("position:") and key.endswith(".location"):
            value_type: ValueType = "position_location"
        else:
            sample = previous if value is None else value
            value_type = "string" if sample is None else _type_of(sample)
        item = MergeConflict(
            conflict_id=conflict_id,
            target_entity_id=row_id,
            field_key=key,
            value_type=value_type,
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
        if not isinstance(old, Position):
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
        self._update(interests=proposed)

    def reconcile(
        self,
        kind: EntityKind,
        row: AmbiguousEntity,
        parent_id: str | None,
        *,
        incoming: Candidate,
    ) -> str | None:
        """Place one extracted entry: update its match, add it, or leave the choice to the owner."""
        incoming_id = entity_id(row)
        found_parent = self.find(parent_id)
        parent = found_parent[2] if found_parent else None
        key = _match_key(row)
        if _tombstone(row, parent) in self.deleted:
            self.reconciled_ids[incoming_id] = None
            return None

        if isinstance(row, CandidateSkill):
            row = self._with_reconciled_refs(row)
        current = [item for item in self.rows(kind, parent_id) if entity_id(item) in self.baseline_ids]
        matches = [item for item in current if _match_key(item) == key]
        possible = [] if matches else [item for item in current if _possibly_same(item, row)]
        claimed = len(matches) == 1 and entity_id(matches[0]) in self.claimed_targets
        occurrence_key = (kind, parent_id or "", *key)
        occurrence = self.key_occurrences.get(occurrence_key, 0)
        self.key_occurrences[occurrence_key] = occurrence + 1
        if len(matches) > 1 or possible or claimed:
            suffix = (str(occurrence),) if occurrence else ()
            ambiguity_id = stable_id("ambiguity", *occurrence_key, *suffix)
            targets = [entity_id(item) for item in (matches or possible)]
            resolved = self._ambiguous(ambiguity_id, kind, parent_id, targets, row, incoming)
            self.reconciled_ids[incoming_id] = resolved
            return resolved
        return self._apply(kind, row, parent_id, matches[0] if matches else None, incoming=incoming)

    def _with_reconciled_refs(self, skill: CandidateSkill) -> CandidateSkill:
        """The skill's references moved to the ids its entries got."""
        updates = {
            field: _union(
                [resolved for ref in getattr(skill, field) if (resolved := self.reconciled_ids.get(ref))]
            )
            for field in SKILL_REF_FIELDS
            if field in skill.model_fields_set
        }
        return skill.model_copy(update=updates) if updates else skill

    def _ambiguous(
        self,
        ambiguity_id: str,
        kind: EntityKind,
        parent_id: str | None,
        targets: list[str],
        row: AmbiguousEntity,
        incoming: Candidate,
    ) -> str | None:
        """Ask the owner which entry this is, or replay the answer they already gave."""
        skills = tuple(
            skill.name
            for skill in incoming.skills
            if any(entity_id(row) in getattr(skill, field) for field in SKILL_REF_FIELDS)
        )
        existing = self.ambiguities.get(ambiguity_id)
        if (
            existing is None
            or existing.entity_kind != kind
            or existing.parent_entity_id != parent_id
            or existing.candidate_entity_ids != targets
            or existing.linked_skill_names != skills
            or _entity_snapshot(existing.incoming_entity) != _entity_snapshot(row)
        ):
            self.ambiguities[ambiguity_id] = MergeAmbiguity(
                ambiguity_id=ambiguity_id,
                entity_kind=kind,
                parent_entity_id=parent_id,
                candidate_entity_ids=targets,
                incoming_entity=row,
                linked_skill_names=skills,
            )
            return None
        resolved_id = existing.resolved_target_id
        if existing.resolution_status in ("merged_into_existing", "created_new") and self.find(resolved_id):
            assert resolved_id is not None
            self.claimed_targets.add(resolved_id)
            return resolved_id
        return None

    def _apply(
        self,
        kind: EntityKind,
        row: AmbiguousEntity,
        parent_id: str | None,
        old: AmbiguousEntity | None,
        *,
        incoming: Candidate,
    ) -> str:
        nested = _children(row)
        if isinstance(row, CandidateSkill) and old is not None:
            updates = {
                field: _union(getattr(old, field), getattr(row, field))
                for field in SKILL_REF_FIELDS
                if field in row.model_fields_set
            }
            if updates:
                row = row.model_copy(update=updates)
        if old is not None:
            target = entity_id(old)
            self.claimed_targets.add(target)
            updated = self.merge_model(
                old,
                row,
                f"{kind}:{target}",
                exclude={ENTITY_ID_FIELDS[type(row)], "positions", "links"},
                row_id=target,
            )
        else:
            updated = _without_children(row)
            target = entity_id(row)
        self.put(kind, parent_id, updated)
        self.reconciled_ids[entity_id(row)] = target
        if nested is None:
            return target
        child_kind, child_field, children = nested
        if not children and child_field in row.model_fields_set:
            if any(
                path.startswith(f"{child_kind}:{entity_id(item)}.")
                for item in self.rows(child_kind, target)
                for path in self.confirmed
            ):
                self.notices.add(f"{kind}:{target}.{child_field}")
        for child in children:
            self.reconcile(child_kind, child, target, incoming=incoming)
        return target

    def delete(self, row_id: str) -> None:
        found = self.find(row_id)
        if found is None:
            raise CandidateInvariantError("review:entity_not_found")
        kind, parent_id, row = found
        found_parent = self.find(parent_id)
        self.deleted.add(_tombstone(row, found_parent[2] if found_parent else None))
        removed = {(kind, row_id)}
        if nested := _children(row):
            removed.update((nested[0], entity_id(child)) for child in nested[2])
        prefixes = tuple(f"{kind}:{entity}." for kind, entity in removed)
        self.confirmed = {key for key in self.confirmed if not key.startswith(prefixes)}
        self.cleared = {key for key in self.cleared if not key.startswith(prefixes)}
        self.replace_rows(kind, parent_id, [item for item in self.rows(kind, parent_id) if entity_id(item) != row_id])
        removed_ids = {entity for _, entity in removed}
        self._forget(removed_ids)
        if kind == "employment" and not self.candidate.employment:
            self.confirmed.add("employment")

    def _forget(self, removed_ids: set[str]) -> None:
        """Drop every reference to deleted entries: from skills, conflicts and open questions."""
        for skill in self.candidate.skills:
            refs = {
                field: [item for item in getattr(skill, field) if item not in removed_ids]
                for field in SKILL_REF_FIELDS
            }
            self.put("skill", None, skill.model_copy(update=refs))
        self.conflicts = {key: item for key, item in self.conflicts.items() if item.target_entity_id not in removed_ids}
        kept: list[tuple[str, MergeAmbiguity, list[str]]] = []
        dropped_project_ids: set[str] = set()
        for key, item in self.ambiguities.items():
            remaining = [entity for entity in item.candidate_entity_ids if entity not in removed_ids]
            if (
                item.parent_entity_id in removed_ids
                or item.resolved_target_id in removed_ids
                or (item.resolution_status == "pending" and not remaining)
            ):
                if item.entity_kind == "project":
                    dropped_project_ids.add(entity_id(item.incoming_entity))
                continue
            kept.append((key, item, remaining))

        excluded_project_ids = removed_ids | dropped_project_ids
        self.ambiguities = {
            key: _pruned_ambiguity(item, remaining, removed_ids, excluded_project_ids)
            for key, item, remaining in kept
        }

    def human_upsert(
        self,
        row: AmbiguousEntity,
        parent_id: str | None,
        *,
        keep_unknown: bool = False,
    ) -> None:
        kind, row_id = ENTITY_KINDS[type(row)], entity_id(row)
        found = self.find(row_id)
        nested = _children(row)
        supplied = row.model_fields_set - {ENTITY_ID_FIELDS[type(row)], "positions", "links"}
        if found:
            if found[:2] != (kind, parent_id):
                raise CandidateInvariantError("review:entity_parent_is_immutable")
            row = self._edit_existing(found, row, supplied, keep_unknown=keep_unknown)
        else:
            row = _without_children(row)
            self._insert(kind, parent_id, row, supplied, keep_unknown=keep_unknown)
        for child in nested[2] if nested else ():
            if keep_unknown:
                child = self._with_known_id(child, row_id)
            self.human_upsert(child, row_id, keep_unknown=keep_unknown)
        parent = self.find(parent_id)
        self.deleted.discard(_tombstone(row, parent[2] if parent else None))

    def _edit_existing(
        self, found: EntityRef, row: AmbiguousEntity, supplied: set[str], *, keep_unknown: bool,
    ) -> AmbiguousEntity:
        """Apply the supplied fields; ``keep_unknown`` leaves what the new entry does not say."""
        kind, parent_id, existing = found
        updates: dict[str, object] = {}
        for field in supplied:
            value: object = getattr(row, field)
            if keep_unknown and (value is None or _is_unknown_date(value)):
                continue
            if keep_unknown and isinstance(existing, CandidateSkill) and field in SKILL_REF_FIELDS:
                if not value:
                    continue
                value = _union(getattr(existing, field), cast(list[str], value))
            updates[field] = value
        updates = _normalize_current_pair(existing, updates)
        if not updates:
            return existing
        updated = _revalidated(existing, updates, "review:invalid_field_value")
        self.put(kind, parent_id, updated)
        for field, value in updates.items():
            self._mark(f"{kind}:{entity_id(existing)}.{field}", cleared=value is None)
        return updated

    def _insert(
        self, kind: EntityKind, parent_id: str | None, row: AmbiguousEntity, supplied: set[str], *,
        keep_unknown: bool,
    ) -> None:
        self.put(kind, parent_id, row)
        for field in supplied:
            value = getattr(row, field)
            key = f"{kind}:{entity_id(row)}.{field}"
            if value is None:
                if not keep_unknown:
                    self._mark(key, cleared=True)
            elif value != "" and value != [] and not _is_unknown_date(value):
                self._mark(key, cleared=False)

    def _with_known_id(self, child: AmbiguousEntity, parent_id: str) -> AmbiguousEntity:
        """The child under the id of the stored entry it matches."""
        for known in self.rows(ENTITY_KINDS[type(child)], parent_id):
            if _match_key(known) == _match_key(child):
                return child.model_copy(update={ENTITY_ID_FIELDS[type(child)]: entity_id(known)})
        return child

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


def _merge_extraction(editor: _Editor, incoming: Candidate) -> None:
    if "personal_info" in incoming.model_fields_set:
        merged = editor.merge_model(editor.candidate.personal_info, incoming.personal_info, "personal_info")
        editor.candidate = editor.candidate.model_copy(update={"personal_info": merged})
    editor.merge_interests(incoming)
    if "professional_summary" in incoming.model_fields_set:
        editor.candidate = editor.merge_model(
            editor.candidate, incoming, "", exclude=Candidate.model_fields.keys() - {"professional_summary"}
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
    _merge_extraction(editor, incoming)
    candidate = editor.finish()
    previous = existing_review or IntakeReviewState(base_revision=0)
    preserved = tuple(gap for gap in previous.gaps if is_preserved_gap(gap))
    reconciled_gaps = _reconcile_extraction_gaps(extraction_gaps, editor, candidate)
    gaps = tuple(
        compute_intake_gaps(
            candidate,
            sensitivity_flags=sensitivity_flags,
            empty_collection_notices=tuple(editor.notices),
            extra_gaps=(*preserved, *reconciled_gaps),
        )
    )
    prior_gaps = {gap.gap_id for gap in previous.gaps}
    conflicts, ambiguities = tuple(editor.conflicts.values()), tuple(editor.ambiguities.values())
    has_delta = (
        candidate != baseline
        or any(gap.gap_id not in prior_gaps for gap in gaps)
        or conflicts != previous.conflicts
        or ambiguities != previous.ambiguities
    )
    if baseline.intake_status == "draft" or has_delta:
        candidate = candidate.model_copy(update={"intake_status": "in_review"})
    review = IntakeReviewState(
        base_revision=candidate.revision,
        upfront_facts_reviewed=previous.upfront_facts_reviewed,
        gaps=gaps,
        conflicts=conflicts,
        ambiguities=ambiguities,
    )
    return MergeResult(candidate, review, has_delta)


def _apply_edits(editor: _Editor, patch: ReviewPatchCommand) -> None:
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


def _resolve_conflict(editor: _Editor, resolution: ConflictResolution, now: datetime) -> None:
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
        update={"resolution_status": status, "resolved_at": now}
    )


def _resolve_ambiguity(editor: _Editor, choice: AmbiguityResolution, now: datetime) -> None:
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
            _link_skills(editor, ambiguity, target_id)
    editor.ambiguities[ambiguity.ambiguity_id] = ambiguity.model_copy(
        update={"resolution_status": status, "resolved_target_id": target_id, "resolved_at": now}
    )


def _link_skills(editor: _Editor, ambiguity: MergeAmbiguity, target_id: str) -> None:
    """Point the skills the incoming entry named at the entry it became."""
    field = "position_ids" if ambiguity.entity_kind == "position" else "project_ids"
    named = {match_text(name) for name in ambiguity.linked_skill_names}
    for skill in editor.candidate.skills:
        if match_text(skill.name) in named:
            editor.put("skill", None, skill.model_copy(update={field: _union(getattr(skill, field), (target_id,))}))


def _acknowledged_gaps(review: IntakeReviewState, patch: ReviewPatchCommand) -> set[str]:
    """The gaps this patch accepts; a missing required fact cannot be waved through."""
    acknowledged = set(patch.acknowledge_gap_ids)
    if acknowledged - {gap.gap_id for gap in review.gaps}:
        raise CandidateInvariantError("review:unknown_gap_id")
    if any(gap.reason == "required_fact_missing" for gap in review.gaps if gap.gap_id in acknowledged):
        raise CandidateInvariantError("review:cannot_acknowledge_required_gap")
    return acknowledged


def _reviewed_gaps(review: IntakeReviewState, result: Candidate, acknowledged: set[str]) -> tuple[IntakeGap, ...]:
    """The gaps of the edited profile, keeping the earlier ones about entries that still exist."""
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
    return tuple(
        gap for gap in compute_intake_gaps(result, extra_gaps=preserved) if gap.gap_id not in acknowledged
    )


def apply_human_review_patch(
    candidate: Candidate,
    review: IntakeReviewState,
    patch: ReviewPatchCommand,
    *,
    now: datetime,
) -> tuple[Candidate, IntakeReviewState]:
    if candidate.candidate_id != patch.candidate_id or candidate.revision != patch.expected_revision:
        raise StaleRevisionError("candidate:stale_review_patch")
    acknowledged = _acknowledged_gaps(review, patch)
    editor = _Editor(candidate, review)
    _apply_edits(editor, patch)
    for resolution in patch.conflict_resolutions:
        _resolve_conflict(editor, resolution, now)
    for choice in patch.ambiguity_resolutions:
        _resolve_ambiguity(editor, choice, now)

    result = editor.finish()
    updated = review.model_copy(
        update={
            "gaps": _reviewed_gaps(review, result, acknowledged),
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


_Entities = Mapping[str, EntityRef]


def _check_gap(gap: IntakeGap, entities: _Entities) -> None:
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


def _check_ambiguity(ambiguity: MergeAmbiguity, entities: _Entities, ambiguous_projects: set[str]) -> None:
    if ambiguity.parent_entity_id is not None:
        parent = entities.get(ambiguity.parent_entity_id)
        expected_parent = "employment" if ambiguity.entity_kind == "position" else "project"
        if parent is None or parent[0] != expected_parent:
            raise CandidateInvariantError("review:invalid_ambiguity_parent")
    if ambiguity.resolution_status == "pending":
        for target_id in ambiguity.candidate_entity_ids:
            target = entities.get(target_id)
            if target is None or target[:2] != (ambiguity.entity_kind, ambiguity.parent_entity_id):
                raise CandidateInvariantError("review:invalid_ambiguity_target")
        if isinstance(ambiguity.incoming_entity, CandidateSkill):
            _check_skill_refs(ambiguity.incoming_entity, entities)
    for project_id in ambiguity.linked_project_ids:
        project = entities.get(project_id)
        if (project is None or project[0] != "project") and project_id not in ambiguous_projects:
            raise CandidateInvariantError("review:invalid_linked_project")


def _check_skill_refs(skill: CandidateSkill, entities: _Entities) -> None:
    for field in SKILL_REF_FIELDS:
        refs: list[str] = getattr(skill, field)
        expected_kind = field.removesuffix("_ids")
        if len(set(refs)) != len(refs) or any(
            (entry := entities.get(ref_id)) is None or entry[0] != expected_kind for ref_id in refs
        ):
            raise CandidateInvariantError("review:invalid_ambiguity_skill_reference")


def validate_review_state(candidate: Candidate, review: IntakeReviewState) -> None:
    entities: _Entities = {entity_id(row): (kind, parent_id, row) for kind, parent_id, row in candidate.entities()}
    ambiguous_projects = {
        entity_id(item.incoming_entity) for item in review.ambiguities if item.entity_kind == "project"
    }
    for gap in review.gaps:
        _check_gap(gap, entities)
    for ambiguity in review.ambiguities:
        _check_ambiguity(ambiguity, entities, ambiguous_projects)
    for conflict in review.conflicts:
        if conflict.resolution_status == "pending" and conflict.target_entity_id is not None:
            target = entities.get(conflict.target_entity_id)
            if target is None or not conflict.field_key.startswith(f"{target[0]}:{conflict.target_entity_id}."):
                raise CandidateInvariantError("review:invalid_conflict_target")
