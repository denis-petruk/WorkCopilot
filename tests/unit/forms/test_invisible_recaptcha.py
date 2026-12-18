"""Greenhouse forms embed an invisible reCAPTCHA anchor and its badge on every page; that alone is not a challenge.

Regression: the form stage paused for a human on every Greenhouse page, and ``captcha_status`` never reported
success because the badge stays, so the posting waited until the user gave up. A visible challenge still pauses.
"""

from __future__ import annotations

import pytest

from job_automation.forms.domain.page import PageSnapshot, detect_challenge

_QUERY = "ar=1&k=SITEKEY&co=ORIGIN&hl=en&v=VERSION"
_INVISIBLE_ENTERPRISE = f"https://www.recaptcha.net/recaptcha/enterprise/anchor?{_QUERY}&size=invisible&cb=CB"
_INVISIBLE_API2 = f"https://www.google.com/recaptcha/api2/anchor?{_QUERY}&size=invisible&cb=CB"
_CHECKBOX = f"https://www.google.com/recaptcha/api2/anchor?{_QUERY}&size=normal&cb=CB"
_BFRAME = "https://www.recaptcha.net/recaptcha/enterprise/bframe?hl=en&v=VERSION&k=SITEKEY"
_BADGE = ("grecaptcha-badge", "grecaptcha-logo")


@pytest.mark.parametrize(
    ("frames", "markers", "expected"),
    [
        ((_INVISIBLE_ENTERPRISE,), _BADGE, False),  # the live Greenhouse page before any interaction
        ((_INVISIBLE_API2,), _BADGE, False),
        ((_INVISIBLE_ENTERPRISE, _BFRAME), _BADGE, True),  # the invisible widget escalated to a visible challenge
        ((_CHECKBOX,), (), True),  # the "I'm not a robot" checkbox needs a human
        ((_INVISIBLE_ENTERPRISE,), ("g-recaptcha",), True),  # an explicit challenge container still counts
        (("https://newassets.hcaptcha.com/captcha/v1/frame?size=invisible",), (), True),  # other hosts unchanged
    ],
)
def test_invisible_recaptcha_anchor_alone_is_not_a_challenge(
    frames: tuple[str, ...], markers: tuple[str, ...], expected: bool
) -> None:
    assert detect_challenge(PageSnapshot(frames=frames, markers=markers)) is expected
