"""What the owner reads before approving has no markup in it."""

import re

from job_automation.tailoring.domain.documents import preview_lines

DOCUMENT = """# Alex Sample
---
## Skills
Languages: C#, C++, Python (`__init__`, snake_case)
**Developer**, Example Co (2024 - 2025)
- Built a **fast** LLM-powered service
* Cut *latency* by 40%
***
+ ***Shipped*** it"""


def test_the_preview_has_no_markup_and_keeps_the_words() -> None:
    lines = preview_lines(DOCUMENT)

    assert lines == [
        ("heading", "Alex Sample"),
        ("heading", "Skills"),
        ("text", "Languages: C#, C++, Python (__init__, snake_case)"),
        ("strong", "Developer, Example Co (2024 - 2025)"),
        ("item", "Built a fast LLM-powered service"),
        ("item", "Cut latency by 40%"),
        ("item", "Shipped it"),
    ]
    assert not any(re.search(r"[*`]|^[-+#]|---", words) for _, words in lines)
