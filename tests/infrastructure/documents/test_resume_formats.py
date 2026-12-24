"""A Word file and a text file are read like a PDF; the file's content says which it is, not its name."""

from __future__ import annotations

import io
import zipfile

import pytest

from job_automation.infrastructure.documents import docx_text
from job_automation.infrastructure.documents.decoder import LocalDocumentDecoder
from job_automation.shared.errors import DocumentDecodeError

_NS = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
    'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
)


def _p(text: str, props: str = "") -> str:
    return f"<w:p><w:pPr>{props}</w:pPr><w:r><w:t>{text}</w:t></w:r></w:p>"


def _docx(body: str, *, header: str = "", links: dict[str, str] | None = None) -> bytes:
    rels = "".join(f'<Relationship Id="{i}" Target="{t}"/>' for i, t in (links or {}).items())
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as file:
        file.writestr("word/document.xml", f"<w:document {_NS}><w:body>{body}</w:body></w:document>")
        file.writestr("word/_rels/document.xml.rels", f"<Relationships>{rels}</Relationships>")
        for number in (1, 2) if header else ():  # the first page and the others
            file.writestr(f"word/header{number}.xml", f"<w:hdr {_NS}>{header}</w:hdr>")
    return buffer.getvalue()


def _read(data: bytes) -> str:
    return LocalDocumentDecoder(max_bytes=10**6, max_pages=5).decode(data)


def test_a_word_file_gives_its_lines_in_reading_order() -> None:
    cell = "<w:tc>{}</w:tc>".format
    text = _read(_docx(
        _p("Experience", '<w:pStyle w:val="Heading1"/><w:numPr/>')
        + f"<w:tbl><w:tr>{cell(_p('Example Corp'))}{cell(_p('2021 - 2023'))}</w:tr></w:tbl>"
        + _p("Built an API", "<w:numPr/>") + _p("Wrote tests", '<w:pStyle w:val="ListBullet"/>')
        + f"<w:tbl><w:tr>{cell(_p('Python') + _p('SQL'))}{cell(_p('Go'))}</w:tr></w:tbl>",
        header=_p("Mina Example"),
    ))  # fmt: skip
    assert text.split("\n") == [
        "Mina Example", "Experience", "Example Corp\t2021 - 2023", "• Built an API", "• Wrote tests",
        "Python", "SQL", "Go",
    ]  # fmt: skip


def test_text_a_person_does_not_see_in_word_is_left_out() -> None:
    seen = _read(_docx(
        "<w:p><w:pPr><w:tabs><w:tab/></w:tabs></w:pPr><w:r><w:t>Seen</w:t><w:tab/><w:t>too</w:t></w:r>"
        "<w:r><w:rPr><w:vanish/></w:rPr><w:t>hidden</w:t></w:r>"
        '<w:r><w:rPr><w:vanish w:val="0"/></w:rPr><w:t>!</w:t></w:r>'
        "<w:del><w:r><w:delText>deleted</w:delText></w:r></w:del>"
        "<w:moveFrom><w:r><w:t>moved</w:t></w:r></w:moveFrom></w:p>"
        f"<mc:AlternateContent><mc:Choice>{_p('Box')}</mc:Choice><mc:Fallback>{_p('Box')}</mc:Fallback>"
        "</mc:AlternateContent>"
    ))  # fmt: skip
    assert seen == "Seen\ttoo!\nBox"


def test_a_link_behind_a_word_is_listed_once_and_only_web_links() -> None:
    link = '<w:hyperlink r:id="{}"><w:r><w:t>{}</w:t></w:r></w:hyperlink>'.format
    text = _read(_docx(
        f"<w:p>{link('a', 'Code')}{link('a', ' again')}{link('b', ' github.com/mina')}{link('c', ' mail')}</w:p>",
        links={"a": "https://github.com/mina/app", "b": "https://github.com/mina", "c": "mailto:m@example.test"},
    ))
    assert text.endswith("\n\nLinks:\nhttps://github.com/mina/app") and "mailto" not in text


def test_a_text_file_is_read_as_it_is() -> None:
    assert _read("\ufeffMina Example\r\nПрограммист".encode()) == "Mina Example\nПрограммист"


@pytest.mark.parametrize(("data", "code"), [
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "unsupported_format"),  # an old .doc
    (b"\x89PNG\r\n\x1a\n\0", "unsupported_format"),
    (b"PK\x03\x04broken", "invalid_document"),
    (_docx(""), "empty"),
])  # fmt: skip
def test_a_file_it_cannot_read_is_refused_with_the_reason(data: bytes, code: str) -> None:
    with pytest.raises(DocumentDecodeError, match=code):
        _read(data)


def test_text_that_could_grow_without_end_is_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    good = _docx(_p("Mina"))
    assert _read(good) == "Mina"
    monkeypatch.setattr(docx_text, "_MAX_PART_BYTES", 50)
    with pytest.raises(DocumentDecodeError):
        _read(good)
    monkeypatch.undo()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as file:
        file.writestr("word/document.xml", f'<!DOCTYPE d [<!ENTITY a "Mina">]><w:p {_NS}><w:t>&a;</w:t></w:p>')
    with pytest.raises(DocumentDecodeError):
        _read(buffer.getvalue())
