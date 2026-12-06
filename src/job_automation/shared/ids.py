"""Stable identifiers for domain facts."""

import hashlib
import json
from typing import NewType

RequestId = NewType("RequestId", str)


def stable_id(prefix: str, *parts: str, occurrence: int = 0) -> str:
    if not prefix or occurrence < 0:
        raise ValueError("prefix must be nonempty and occurrence nonnegative")
    content = json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(content.encode()).hexdigest()
    return f"{prefix}-{digest}-{occurrence}"
