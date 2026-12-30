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
    Prevent a process launch when cancellation is already pending.

    Parameters
    ----------
    tmp_path : Path
        Working directory for the cancelled command.

    Returns
    -------
    None
        Verify the cancellation message and confirm that no child process starts.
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

    Parameters
    ----------
    tmp_path : Path
        Working directory shared by the child process and its descendant.

    Returns
    -------
    None
        Check that the descendant releases its lock after cancellation.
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

    Parameters
    ----------
    tmp_path : Path
        Working directory for the process writing to both output streams.

    Returns
    -------
    None
        Compare both captured streams with the complete output of the child process.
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
    Preserve the original timeout across cancellation polls.

    Parameters
    ----------
    tmp_path : Path
        Working directory for the long-running process.

    Returns
    -------
    None
        Check that the timeout expires without a cancellation signal.
    """
    event = Event()
    timeout = 0.25
    runner = Runner(cancel_event=event)
    with pytest.raises(ProcessError) as error:
        runner.run(
            [sys.executable, "-I", "-c", "import time; time.sleep(5)"],
            cwd=tmp_path,
            timeout=timeout,
        )
    assert str(error.value) == MESSAGES["process_timeout"].format(timeout=timeout)
    assert not event.is_set()
