"""A line the owner was told stays here reaches no later request either (synthetic)."""

from __future__ import annotations

from evals.dataset import load
from evals.stages import privacy


def test_no_withheld_or_marked_word_reaches_any_request() -> None:
    result = privacy.run(load())
    metric = {m.name: m for m in result.metrics}["privacy.withheld_words_sent"]
    assert metric.n > 0 and metric.value == 0, result.failures
