"""Submit is clicked in one place, for auto submit only. Every way to act on a page control is listed here."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator

from tests.support.import_scan import SOURCE

_ACTS = {"click", "dblclick", "tap", "press", "dispatch_event", "set_checked", "check", "submit"}
# (function, method) in the Chrome page adapter: opening a dropdown, choosing in it, closing it, ticking a box.
_ALLOWED = {("_options", "click"), ("_pick", "click"), ("_escape", "press"), ("fill", "set_checked")}
_IN_PAGE = re.compile(r"\.click\(|\.submit\(|requestSubmit|dispatchEvent\(")  # the same from a script in the page


def _calls(tree: ast.AST, function: str = "") -> Iterator[tuple[str, str, ast.Call]]:
    for node in ast.iter_child_nodes(tree):
        inside = node.name if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) else function
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _ACTS:
            yield function, node.func.attr, node
        yield from _calls(node, inside)


def test_only_auto_submit_can_click_the_final_submit_button() -> None:
    found: set[tuple[str, str, str]] = set()
    for path in SOURCE.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text)
        for function, method, call in _calls(tree):
            found.add((path.name, function, method))
            if method == "press":
                assert [ast.literal_eval(a) for a in call.args] == ["Escape"], "Enter would send a form"
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert not _IN_PAGE.search(node.value), path.name
    auto_submit = {("chrome_page.py", "submit", "click"), ("run_context.py", "submit", "submit")}
    assert found == {("chrome_page.py", function, method) for function, method in _ALLOWED} | auto_submit
