"""The text and web links of a Word file (.docx): a zip of XML, read without another library."""

from __future__ import annotations

from io import BytesIO
from xml.etree import ElementTree
from zipfile import ZipFile

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_REL_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_MAX_PART_BYTES = 20_000_000  # unpacked: a small zip can hold a huge file
_MARKS = {"tab": "\t", "br": "\n", "cr": "\n", "noBreakHyphen": "-"}
# Settings, text that was moved away, and the second copy Word keeps of a text box for old versions.
_SKIPPED = {f"{_W}pPr", f"{_W}rPr", f"{_W}moveFrom",
            "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"}  # fmt: skip


def _part(file: ZipFile, name: str) -> ElementTree.Element:
    if file.getinfo(name).file_size > _MAX_PART_BYTES:
        raise ValueError("part_too_large")
    data = file.read(name)
    if b"<!DOCTYPE" in data:  # Word never writes one; it could define text that grows without end
        raise ValueError("doctype")
    return ElementTree.fromstring(data)


def _is_hidden(run: ElementTree.Element) -> bool:
    mark = run.find(f"{_W}rPr/{_W}vanish")
    return mark is not None and mark.get(f"{_W}val", "1") not in ("0", "false", "off")


def _bullet(paragraph: ElementTree.Element) -> str:
    named = paragraph.find(f"{_W}pPr/{_W}pStyle")
    style = "" if named is None else named.get(f"{_W}val", "")
    listed = paragraph.find(f"{_W}pPr/{_W}numPr") is not None or style.startswith("ListBullet")
    return "• " if listed and not style.startswith("Heading") else ""


def _walk(node: ElementTree.Element, line: list[str], lines: list[str], links: list[str]) -> None:
    """Adds the words under ``node`` to ``line``, and each whole paragraph under it to ``lines``."""
    for child in node:
        name = child.tag.removeprefix(_W)
        if child.tag in _SKIPPED or (name == "r" and _is_hidden(child)):
            continue
        if name == "p":
            words: list[str] = []
            _walk(child, words, lines, links)
            text = "".join(words)
            lines.append(_bullet(child) + text if text.strip() else "")
        elif name == "tr":  # "Company | dates" is one line, two columns of text are not
            cells: list[list[str]] = []
            for cell in child.iterfind(f"{_W}tc"):
                cells.append([])
                _walk(cell, [], cells[-1], links)
            lines += ["\t".join(c[0] for c in cells if c)] if all(len(c) <= 1 for c in cells) else sum(cells, [])
        elif name == "t":
            line.append(child.text or "")
        elif name in _MARKS:
            line.append(_MARKS[name])
        else:
            if name == "hyperlink":
                links.append(child.get(_REL_ID, ""))
            _walk(child, line, lines, links)


def docx_text(data: bytes) -> tuple[str, list[str]]:
    """The page headers, the text and the footers, then the addresses its links open."""
    with ZipFile(BytesIO(data)) as file:
        names = file.namelist()
        around = {kind: sorted(n for n in names if n.startswith(f"word/{kind}")) for kind in ("header", "footer")}
        blocks: list[str] = []
        uris: list[str] = []
        for name in (*around["header"], "word/document.xml", *around["footer"]):
            lines: list[str] = []
            links: list[str] = []
            _walk(_part(file, name), [], lines, links)
            if (block := "\n".join(lines).strip()) not in blocks:  # one header may be stored for each kind of page
                blocks.append(block)
            rels = name.replace("word/", "word/_rels/") + ".rels"
            if links and rels in names:
                targets = {rel.get("Id"): rel.get("Target", "") for rel in _part(file, rels)}
                uris += [targets.get(link, "") for link in links]
    return "\n".join(filter(None, blocks)), uris
