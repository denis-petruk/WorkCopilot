"""Four invented people whose rights differ: every rule for forms has to hold for each of them."""

from __future__ import annotations

from job_automation.candidate.domain.facts import stated_terms
from job_automation.candidate.domain.models import ApplicationProfile, Candidate, Link, Location
from tests.support.sample_data import build_candidate, sample_forms_candidate

STATED = "Notice period: 4 weeks\nBound by a non-compete until June\nPlease do not contact my current employer"


def _person(
    home: Location, citizenship: str | None, profile: ApplicationProfile | None = None, *, linkedin: bool = False
) -> Candidate:
    base = build_candidate(sample_forms_candidate())
    links = [Link(type="GitHub", url="https://github.com/mina-example")]
    if linkedin:
        links.append(Link(type="LinkedIn", url="https://www.linkedin.com/in/mina-example"))
    info = base.personal_info.model_copy(update={"location": home, "citizenship": citizenship})
    return base.model_copy(update={
        "personal_info": info, "links": links, "application_profile": profile or ApplicationProfile(),
    })  # fmt: skip


_TORONTO = Location(city="Toronto", region="ON", postal_code="M5V 0A0", country="Canada")
_WITH_STREET = _TORONTO.model_copy(update={"street": "1 Sample Street"})
CANADIAN = _person(_WITH_STREET, "Canada", linkedin=True)  # two have a LinkedIn link and a street, two have not
AMERICAN = _person(Location(city="Austin", region="TX", postal_code="73301", country="United States"), "United States")
SPONSOR_LINE = "Requires sponsorship to work in Canada"
SPONSORED = _person(
    _WITH_STREET, "India", ApplicationProfile().model_copy(update=stated_terms(SPONSOR_LINE)), linkedin=True
)
BOUND = _person(_TORONTO, None, ApplicationProfile().model_copy(update=stated_terms(STATED)))
SILENT = _person(_TORONTO, "India")  # needs a sponsor too, and says so nowhere: the app cannot know
PEOPLE = {"canadian": CANADIAN, "american": AMERICAN, "sponsored": SPONSORED, "bound": BOUND, "silent": SILENT}
