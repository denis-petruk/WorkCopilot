"""S23-03: live bench preflight fails closed on any unset model setting (D6, D7)."""

from __future__ import annotations

from pathlib import Path

import pytest

from job_automation.entrypoints.config import AppSettings, PreflightError, preflight_live_bench


def _settings(tmp_path: Path, *, extract: str, writer: str, form: str) -> AppSettings:
    return AppSettings(
        app_data_root=tmp_path / "data",
        model_extract=extract,
        model_writer=writer,
        model_form=form,
    )


@pytest.mark.parametrize(
    ("unset_field", "code"),
    [
        ("extract", "config:model_extract_unset"),
        ("writer", "config:model_writer_unset"),
        ("form", "config:model_form_unset"),
    ],
)
def test_preflight_live_bench_unset_model_raises(tmp_path: Path, unset_field: str, code: str) -> None:
    values = {"extract": "qwen-a", "writer": "qwen-b", "form": "qwen-c"}
    values[unset_field] = ""
    settings = _settings(tmp_path, **values)

    with pytest.raises(PreflightError) as excinfo:
        preflight_live_bench(settings)

    assert excinfo.value.code == code


def test_preflight_live_bench_whitespace_model_counts_as_unset(tmp_path: Path) -> None:
    settings = _settings(tmp_path, extract="qwen-a", writer="   \t ", form="qwen-c")

    with pytest.raises(PreflightError) as excinfo:
        preflight_live_bench(settings)

    assert excinfo.value.code == "config:model_writer_unset"


def test_preflight_live_bench_first_missing_setting_wins(tmp_path: Path) -> None:
    settings = _settings(tmp_path, extract="", writer="", form="")

    with pytest.raises(PreflightError) as excinfo:
        preflight_live_bench(settings)

    assert excinfo.value.code == "config:model_extract_unset"


def test_preflight_live_bench_all_set_ok(tmp_path: Path) -> None:
    settings = _settings(tmp_path, extract="qwen-a", writer="qwen-b", form="qwen-c")

    assert preflight_live_bench(settings) is None  # type: ignore[func-returns-value]
