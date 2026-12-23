"""Chrome for tests with no way out: no proxy and no name resolves, so a page's own links reach nothing."""

from __future__ import annotations

OFFLINE_ARGS = ["--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost"]
