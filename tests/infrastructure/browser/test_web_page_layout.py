"""What a person confirms must be readable: nothing typed into the profile form is cut off (synthetic data)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from job_automation.entrypoints import web
from job_automation.infrastructure.browser.chrome_page import ChromePage
from tests.infrastructure.browser.test_chrome_page_greenhouse import _run

_ASSETS = Path(web.__file__).parent / "web_assets"
_EMAIL = "jordan.quillfeather@example.test"


def test_a_full_email_address_is_visible_in_the_profile_form() -> None:
    page_html = (_ASSETS / "index.html").read_text(encoding="utf-8").split("<script")[0]
    style = f"<style>{(_ASSETS / 'app.css').read_text(encoding='utf-8')}</style>"

    async def scenario(tab: Any, _: ChromePage) -> int:
        await tab.set_viewport_size({"width": 1280, "height": 900})
        return int(await tab.evaluate(
            """(email) => {
              document.getElementById('profile-form').hidden = false;
              const fields = ['First name', 'Last name', 'Email', 'Phone number'].map((name) => {
                const label = document.createElement('label'), input = document.createElement('input');
                input.value = name === 'Email' ? email : 'x';
                label.append(name, input);
                return label;
              });
              document.getElementById('fields').replaceChildren(...fields);
              const box = fields[2].querySelector('input');
              return box.scrollWidth - box.clientWidth;
            }""",
            _EMAIL,
        ))  # fmt: skip

    assert _run(scenario, page_html.replace("</head>", style + "</head>")) <= 0


def test_the_key_box_is_never_a_password_field() -> None:
    """Chrome offers to save whatever was typed into a field that was ever a password field."""
    page = (_ASSETS / "index.html").read_text(encoding="utf-8")
    box = page[page.index('<input id="key"') :].split(">", 1)[0]
    assert 'type="text"' in box and 'class="secret"' in box
