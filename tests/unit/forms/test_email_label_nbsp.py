"""S31-08: a form label with a no-break space matches its plain-space spelling (NFKC via normalize_label)."""

from __future__ import annotations

from job_automation.candidate.domain.models import Candidate, PersonalInfo
from job_automation.forms.domain.fill import expected
from job_automation.forms.domain.page import FormField
from job_automation.jobs.domain.policies import normalize_label


def test_email_label_nbsp_filled() -> None:
    assert normalize_label("Email address\xa0*") == normalize_label("Email address *")


def test_email_label_nbsp_fills_the_stored_email() -> None:  # review-5 F3, synthetic data
    candidate = Candidate.model_construct(
        candidate_id="cand-1", personal_info=PersonalInfo(email="maya.synthetic@example.com")
    )
    field = FormField(id="email", label="Email address\xa0*", kind="text")
    assert expected(candidate, field) == "maya.synthetic@example.com"
