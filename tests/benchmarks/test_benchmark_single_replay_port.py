"""Benchmark harnesses share one replay port."""

from __future__ import annotations

import inspect

from job_automation.benchmarks import forms as form_benchmark
from job_automation.benchmarks import match as match_benchmark
from job_automation.benchmarks import tailor as tailor_benchmark
from job_automation.entrypoints import bootstrap


def test_cleanup_items_have_one_replay_port_and_no_ignores() -> None:
    """S09-09"""
    assert tailor_benchmark._Recorded is form_benchmark.Recorded is match_benchmark.Recorded
    for module in (form_benchmark, match_benchmark):
        assert "type: ignore" not in inspect.getsource(module)
    assert not hasattr(bootstrap, "_noop")
