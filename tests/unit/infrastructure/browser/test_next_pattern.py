"""Only explicit non-submit navigation labels can be considered for an automatic click."""

from job_automation.infrastructure.browser.chrome_page import _NEXT


def test_navigation_never_uses_submit_or_loose_text_matches() -> None:
    assert all(_NEXT.fullmatch(label) for label in ("Save & Continue", "Next", "Continue", "Next step"))
    assert not any(
        _NEXT.fullmatch(label) for label in ("Save", "Continue and submit", "Continue anyway", "See next jobs")
    )
