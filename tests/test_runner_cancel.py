"""
Exercise cancellation from a terminal while the installer runs on a worker thread.
"""

import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Event
from unittest.mock import patch

import pytest
from orionis_installer.exceptions import Cancelled, ProcessError
from orionis_installer.messages import MESSAGES
from orionis_installer.processes import Runner


def test_cancelled_runner_starts_no_new_tools(tmp_path: Path) -> None:
    """
    A signal already set when a tool starts must prevent the spawn itself.
    """
    event = Event()
    runner = Runner(cancel_event=event)
    event.set()
    with patch("subprocess.Popen") as spawn, pytest.raises(Cancelled) as error:
        runner.run([sys.executable, "-I", "-V"], cwd=tmp_path, check=False)
    spawn.assert_not_called()
    assert str(error.value) == MESSAGES["process_cancelled"]


def test_cancel_worker_releases_descendants(tmp_path: Path) -> None:
    """
    Stop an owned process tree and independently verify its descendant released a lock.
    """
    descendant = """
import sqlite3, time
from pathlib import Path
connection = sqlite3.connect("owned.sqlite")
connection.execute("BEGIN EXCLUSIVE")
Path("ready").touch()
time.sleep(30)
"""
    leader = "import subprocess, sys; subprocess.run([sys.executable, '-I', '-c', sys.argv[1]])"
    event = Event()
    runner = Runner(cancel_event=event)
    with ThreadPoolExecutor(max_workers=1) as worker:
        future = worker.submit(
            runner.run,
            [sys.executable, "-I", "-c", leader, descendant],
            cwd=tmp_path,
            timeout=30,
        )
        try:
            deadline = time.monotonic() + 20
            while not (tmp_path / "ready").exists():
                if future.done():
                    future.result()
                    pytest.fail("The worker exited before acquiring the lock")
                assert time.monotonic() < deadline, "The descendant never acquired its lock"
                time.sleep(0.02)
        finally:
            event.set()
        with pytest.raises(Cancelled) as error:
            future.result(timeout=10)
    assert str(error.value) == MESSAGES["process_cancelled"]
    with closing(sqlite3.connect(tmp_path / "owned.sqlite", timeout=2)) as connection:
        connection.execute("BEGIN EXCLUSIVE")
        connection.rollback()


def test_cancellable_runner_keeps_output_across_polls(tmp_path: Path) -> None:
    """
    Keep large outputs from both pipes exactly once when the operation succeeds.
    """
    script = """
import sys, time
print("x" * 100_000, flush=True)
print("y" * 100_000, file=sys.stderr, flush=True)
time.sleep(0.35)
print("done")
print("warning", file=sys.stderr)
"""
    result = Runner(cancel_event=Event()).run([sys.executable, "-I", "-c", script], cwd=tmp_path)
    assert result.stdout == "x" * 100_000 + "\ndone\n"
    assert result.stderr == "y" * 100_000 + "\nwarning\n"


def test_cancellable_runner_keeps_original_deadline(tmp_path: Path) -> None:
    """
    Each polling interval consumes part of the same process timeout budget.
    """
    event = Event()
    timeout = 0.25
    with pytest.raises(ProcessError) as error:
        Runner(cancel_event=event).run(
            [sys.executable, "-I", "-c", "import time; time.sleep(5)"],
            cwd=tmp_path,
            timeout=timeout,
        )
    assert str(error.value) == MESSAGES["process_timeout"].format(timeout=timeout)
    assert not event.is_set()
