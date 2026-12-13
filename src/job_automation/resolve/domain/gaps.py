"""Gap ranking over the pool of applied jobs and close matches."""

from __future__ import annotations

from collections.abc import Sequence

from job_automation.resolve.domain.models import GapGroup, PoolJob


def rank_gaps(pool: Sequence[PoolJob]) -> tuple[GapGroup, ...]:
    """Gaps shared by more jobs first; equal counts keep first-seen order."""
    seen: dict[str, list[str]] = {}
    for job in pool:
        for gap in job.gaps:
            seen.setdefault(gap, []).append(job.job_id)
    return tuple(GapGroup(g, tuple(j)) for g, j in sorted(seen.items(), key=lambda kv: -len(kv[1])))
