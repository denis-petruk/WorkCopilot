"""Whole résumés with one awkward line or header each: what is personal stays here, what is work goes (synthetic)."""

from __future__ import annotations

import pytest

from job_automation.candidate.domain.contact_block import releasable
from job_automation.candidate.domain.contacts import read_contacts
from job_automation.candidate.domain.identity import WithheldIdentity, withhold_identity
from job_automation.infrastructure.documents.decoder import LocalDocumentDecoder

_NAME = ("Verity", "Coldstream")
_JOBS = """Experience
Backend Developer, Brightloom Ltd (2021 - 2024)
- Served 2,000 users with 3 Python services
{bullet}- Wrote 30 runbooks for the on-call team
Data Analyst, Corvane Foods, 03/2018 - 11/2020
- Built 12 dashboards in Power BI
Skills
Python 3.12, PostgreSQL 16, Docker, FastAPI
"""
_KEPT = [line for line in _JOBS.replace("{bullet}", "").splitlines() if line != "Experience" and line != "Skills"]


def _decoded(text: str) -> str:
    return LocalDocumentDecoder(max_bytes=100_000, max_pages=5).decode(text.encode(), filename="cv.md").text


def _held(body: str) -> WithheldIdentity:
    return withhold_identity(_decoded(f"Verity Coldstream\nverity.coldstream@example.test\n\n{body}"), _NAME)


# A line, or "line => the part that may not be sent".
_PERSONAL = """
4410 Maplecrest St
4410 Maplecrest Dr, Tulsa, OK
310 W 47th St
77 Quillfeather Ln
910 Quillfeather Circle
48 Larkspur Cres
910 Quillfeather Pkwy, Unit 6
Lives at 4410 Maplecrest Ct, Tulsa
Falkenallee 12
Eulenstr. 7
H.No. 8-3-214/A, Srinagar Colony
Plot 17, Sector 21, Dwarka
m5v 2t6
ls2 7xq
D-50667 Köln
Pune 411 045
Астана, Z05T2F0
４１６-５５５-０１４２ => 555
416\u200b-555\u200b-0142 => 0142
416\u2011555\u20110142 => 0142
416\u00a0555\u00a00142 => 0142
qblart77 [at] mailbox [dot] test => qblart77
qblart77(at)mailbox(dot)test => qblart77
qblart77 @ mailbox.test => qblart77
qblart77＠mailbox.test => qblart77
qblart77@\u200bmailbox.test => qblart77
qblart77%40mailbox.test => qblart77
mailto:qblart77%40mailbox.test => qblart77
qblart77 собака mailbox точка test => qblart77
quietheron.dev
Portfolio at quietheron.dev/work => quietheron
quietheron.github.io => quietheron
quietheron.bsky.social => quietheron
bitbucket.org/quietheron => quietheron
medium.com/@quietheron => quietheron
kaggle.com/quietheron => quietheron
xing.com/profile/quietheron => quietheron
hh.kz/resume/quietheron => quietheron
Xing: quietheron => quietheron
14.03.1991
14 March 1991
b. 14 March 1991
Bday 14 Mar 1991
YOB: 1991
Geb. 14.03.1991
Род. 14.03.1991
14.03.1991 г.р.
Туған күні: 14.03.1991
Data di nascita: 14/03/1991
Age: 34
Aged 34
Female, 34
Alter: 34
Возраст: 34
Reisepass C01X00T47 => C01X00T47
Personalausweis L00X00T47 => L00X00T47
Führerschein B072RRE2I55 => B072RRE2I55
Паспорт N00000017 => N00000017
Төлқұжат N00000017 => N00000017
Voter ID ABC0000017 => ABC0000017
IBAN DE00123456789012345678 => DE001234
KZ00TEST0000000000017
4000000000000017
4000 0000 0000 0017
Sort code 00-00-17 => 00-00-17
DOB fourteen March 1991
Medical history epilepsy since childhood
Supervisor: Petra Ulvang
Emergency contact: Oona Whitlam
Father's name: Edwin Marrow
S/O Mahadev Marrow
"""

_WORK = """
- Security clearance portal rebuilt in React 18
- SIN wave generator in C++17
- National ID API in Go for 3 banks
- Drug test scheduling API used by 14 clinics
- Tax number validation library, 900 downloads
- Social security benefits calculator in React
- Built credit report parser for 3 banks
- Born from a hackathon, the tool has 400 users
- Passport.js login for 40 clients
- Birth registry migration for 12 councils
- Rebuilt 12 Wall Street trading feeds
- Opened 5 Avenue stores in 2020
- Built 21 Drive integrations with Google Drive
- Shipped v2.14.1 on 12.05.2021
- Married the Kaggle: Titanic notebook to 2 APIs in a week of evenings
- Encoded URLs with %20 and %2F in Socket.IO
Program Lead, Booking.com, 2016 - 2018
React @tanstack/query 5, @angular/core 17
"""


def _table(text: str) -> list[str]:
    return [line for line in text.split("\n") if line]


@pytest.mark.parametrize("row", _table(_PERSONAL))
@pytest.mark.parametrize("where", ["footer", "bullet"])
def test_a_personal_line_stays_here_and_costs_no_work_line(row: str, where: str) -> None:
    line, _, secret = row.partition(" => ")
    body = _JOBS.format(bullet=f"- {line}\n") if where == "bullet" else f"{_JOBS.format(bullet='')}\n{line}\n"
    held = _held(body)
    plain = _decoded(line)
    assert (secret or plain) not in held.text
    assert any(plain in kept for kept in held.withheld)
    assert [work for work in _KEPT if work not in held.text] == []
    assert not releasable(plain, _NAME) and not any(plain in line for line in held.releasable)


@pytest.mark.parametrize("line", _table(_WORK))
def test_a_work_line_goes_and_swallows_nothing(line: str) -> None:
    held = _held(_JOBS.format(bullet=f"{line}\n"))
    assert [work for work in (line, *_KEPT) if work not in held.text] == []


def test_every_line_a_private_label_removes_is_listed_and_can_be_released() -> None:
    private = "Security clearance: Secret\n"
    held = _held(_JOBS.format(bullet=private))
    after = _KEPT[2:5]
    assert not any(line in held.text for line in after)
    assert all(line in held.withheld for line in (private.strip(), *after))
    assert set(after) <= set(held.releasable) and private.strip() not in held.releasable
    text = f"Verity Coldstream\n\n{_JOBS.format(bullet=private)}"
    again = withhold_identity(text, _NAME, released_lines=(private.strip(), *after))
    assert all(line in again.text for line in after) and "Secret" not in again.text


@pytest.mark.parametrize(
    ("line", "may_go"),
    [
        ("Children's hospital scheduling app", True), ("Citizen portal in Vue 3", True), ("Married, one child", False),
        ("Bell ringing", True), ("Verity's garden", False), ("COLDSTREAM", False), ("SSN 000-12-3456", False),
        ("Call 416-555-0142", False), ("DOB 14 March 1991", False), ("", False),
        ("Religion: Testic", False), ("Ethnicity: Testic", False), ("Blood group B", False), ("HIV negative", False),
        ("No criminal record", False), ("Convicted in 2011", False), ("Семейное положение: женат", False),
        ("Familienstand: ledig", False), ("Supervisor: Petra Ulvang", False), ("Dr. Oona Whitlam", False),
        ("Nurse, Children's Hospital of Testville (2015 - 2019)", True), ("Salary survey", True),
    ],
)  # fmt: skip
def test_only_a_line_without_contacts_identifiers_or_the_name_can_be_released(line: str, may_go: bool) -> None:
    assert releasable(line, _NAME) is may_go
    held = withhold_identity(f"Verity Coldstream\n\nInterests\n{line}\n", _NAME, released_lines=(line,))
    assert (bool(line) and line in held.text) is may_go
    again = withhold_identity(f"Verity Coldstream\n\nInterests\n{line}\n", _NAME)
    assert (bool(line) and (line in again.releasable or line in again.text)) is may_go


# Header, the name code reads, and whether it may use it without asking.
_HEADERS = [
    ("QUINTERO BALDOVINOS, Marisol\nquintero@example.test", "Quintero Baldovinos", False),
    ("Marisol Andrea\nQuintero Baldovinos\nbaldovinos.m@example.test", "Quintero Baldovinos", False),
    ("Whitcombe\nWhitcombe Partnership\nwhitcombe@example.test", "Whitcombe Partnership", False),
    ("Anneke Kellworth\nTalent Partner\nanneke.k@agency.test\nCandidate: Dmitri Volanov", "Dmitri Volanov", False),
    ("R. Peverell\nReferee\nHugo Stanbrook\nhugo.stanbrook@example.test", "Hugo Stanbrook", False),
    ("Sofia, Bulgaria\nSofia Lakeside\nsofia@example.test", "Sofia Lakeside", False),
    ("Maria del Pilar Ocampo Zurita\nPilar Verde\npilar.oz@example.test", "Pilar Verde", False),
    ("ANA BELMONTE PYTHON SPECIALIST\nabelmonte@example.test", "Ana Belmonte Python Specialist", False),
    ("Eastlake Digital Portfolio\neastlake@example.test", "", False),
    ("Name: Ana Belmonte\nabelmonte@example.test", "Ana Belmonte", True),
    ("Candidate: Ana Belmonte\nabelmonte@example.test\nAna Belmonte", "Ana Belmonte", True),
    ("Senior Developer\nAna Belmonte, PMP\nabelmonte@example.test", "Ana Belmonte", True),
    ("𝗔𝗻𝗮 𝗕𝗲𝗹𝗺𝗼𝗻𝘁𝗲\nabelmonte@example.test", "Ana Belmonte", True),
]


@pytest.mark.parametrize(("header", "name", "certain"), _HEADERS)
def test_an_unclear_header_asks_instead_of_guessing(header: str, name: str, certain: bool) -> None:
    found = read_contacts(_decoded(f"{header}\n\n{_JOBS.format(bullet='')}"))
    info = found.info
    assert (" ".join(filter(None, (info.first_name, info.middle_name, info.last_name))), found.name_certain) == (
        name, certain,
    )  # fmt: skip


def test_decoding_keeps_signs_that_only_look_like_letters() -> None:
    assert _decoded("Cut 40 m² for Widget™ № 7, ½ price\r\nﬁle\u00adsystem\u2028end") == (
        "Cut 40 m² for Widget™ № 7, ½ price\nfilesystem\nend"
    )
