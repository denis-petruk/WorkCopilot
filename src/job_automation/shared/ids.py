"""Stable identifiers for domain facts."""

import hashlib
import json
from typing import NewType

RequestId = NewType("RequestId", str)


def stable_id(prefix: str, *parts: str) -> str:
    content = json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(content.encode()).hexdigest()
    return f"{prefix}-{digest}-0"  # the suffix keeps the ids of stored documents
