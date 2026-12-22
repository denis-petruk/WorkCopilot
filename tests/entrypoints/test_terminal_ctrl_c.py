"""A terminal prompt left waiting on a background thread must not keep a stopped run open."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

_LEFT_WAITING = """
import threading, time
from job_automation.entrypoints import app
app.main(["traces"])
threading.Thread(target=input, args=("review: ",), daemon=True).start()
time.sleep(0.5)
"""


@pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX pseudo-terminal")
def test_the_process_ends_while_a_review_prompt_is_still_waiting(tmp_path: Path) -> None:
    master, slave = os.openpty()  # input() takes the C stdio path only on a real terminal
    env = {**os.environ, "JOB_AGENT_APP_DATA_ROOT": str(tmp_path), "TERM": "xterm"}
    try:
        with subprocess.Popen(
            [sys.executable, "-c", _LEFT_WAITING], stdin=slave, stdout=slave, stderr=slave, env=env
        ) as child:
            try:
                assert child.wait(timeout=20) == 0
            finally:
                child.kill()
    finally:
        os.close(master)
        os.close(slave)
