"""Test isolation: never load the real project ``.env``.

Several dependencies call ``python-dotenv`` or instantiate pydantic settings at
import time. Tests use synthetic values only, so disable dotenv and point
fastmcp at a nonexistent sentinel before collection starts.
"""

import os

os.environ["PYTHON_DOTENV_DISABLED"] = "1"
os.environ["FASTMCP_ENV_FILE"] = os.path.join(
    os.path.dirname(__file__),
    "no-such-fastmcp.env",
)
