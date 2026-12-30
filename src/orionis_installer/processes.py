"""
Isolate child processes and release their resources on failure or cancellation.
"""

from __future__ import annotations
import ctypes
import os
import re
import signal
import subprocess
import threading
import time
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path
from orionis_installer.messages import MESSAGES
from .exceptions import Cancelled, ProcessError

# Start every process with OS and locale settings only. Download tools get
# separate allowlists so application code cannot read installer credentials.
_ENVIRONMENT_ALLOWLIST = frozenset(
    {
        "PATH",
        "SYSTEMROOT",
        "WINDIR",
        "TEMP",
        "TMP",
        "TMPDIR",
        "HOME",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "APPDATA",
        "LOCALAPPDATA",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
        "LANG",
        "LANGUAGE",
        "LC_ALL",
        "LC_CTYPE",
        "TZ",
    }
)
_NETWORK_ALLOWLIST = frozenset(
    {
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE",
        "CURL_CA_BUNDLE",
        "GIT_SSL_CAINFO",
    }
)
_UV_ALLOWLIST = frozenset(
    {
        "UV_SYSTEM_CERTS",
        "UV_NATIVE_TLS",
        "UV_OFFLINE",
        "UV_PYTHON_DOWNLOADS",
        "UV_PYTHON_PREFERENCE",
        "UV_MANAGED_PYTHON",
        "UV_NO_MANAGED_PYTHON",
        "UV_PYTHON_INSTALL_DIR",
        "UV_PYTHON_INSTALL_MIRROR",
        "UV_PYPY_INSTALL_MIRROR",
        "UV_ASTRAL_MIRROR_URL",
        "UV_CACHE_DIR",
        "UV_NO_CACHE",
        "UV_HTTP_TIMEOUT",
        "UV_REQUEST_TIMEOUT",
        "UV_HTTP_CONNECT_TIMEOUT",
        "UV_HTTP_RETRIES",
        "UV_INDEX",
        "UV_DEFAULT_INDEX",
        "UV_INDEX_URL",
        "UV_EXTRA_INDEX_URL",
        "UV_INDEX_STRATEGY",
        "UV_NO_INDEX",
        "UV_FIND_LINKS",
    }
)
_INDEX_CREDENTIAL = re.compile(r"UV_INDEX_[A-Z0-9_]+_(?:USERNAME|PASSWORD)\Z")


def _within(path: Path, root: Path) -> bool:
    """
    Check whether a path equals or descends from a controlled root.

    Parameters
    ----------
    path : Path
        Path to inspect.
    root : Path
        Root delimiting the allowed subtree.

    Returns
    -------
    bool
        Whether the path belongs to the subtree.
    """
    return path == root or root in path.parents


def _trusted_path(path: str, cwd: Path, excluded_roots: Sequence[Path] = ()) -> str:
    """
    Filter executable search entries outside controlled exclusions.

    Parameters
    ----------
    path : str
        Search path separated by the platform's path separator.
    cwd : Path
        Current directory to exclude from implicit executable lookup.
    excluded_roots : Sequence[Path], optional
        Untrusted subtrees to exclude completely.

    Returns
    -------
    str
        Search path containing resolved absolute entries.
    """
    current_directory = cwd.resolve()
    roots = [root.resolve() for root in excluded_roots]
    entries: list[str] = []
    for raw in path.split(os.pathsep):
        if not raw:
            continue
        candidate = Path(raw.strip('"'))
        if not candidate.is_absolute():
            continue
        resolved = candidate.resolve()
        if resolved == current_directory or any(_within(resolved, root) for root in roots):
            continue
        entries.append(str(resolved))
    return os.pathsep.join(entries)


def _allowed_environment(
    source: Mapping[str, str], executable: Path | None
) -> tuple[str, dict[str, str]]:
    """
    Filter environment variables according to the trusted executable name.

    Parameters
    ----------
    source : Mapping[str, str]
        Unfiltered variables supplied by the caller.
    executable : Path or None
        Absolute path of the program, when known.

    Returns
    -------
    tuple[str, dict[str, str]]
        Program name and the subset of variables permitted for this program.
    """
    name = executable.name if executable is not None and executable.is_absolute() else ""
    if os.name == "nt":
        name = name.casefold()
        if name.endswith((".exe", ".com")):
            name = name[:-4]
    allowed = _ENVIRONMENT_ALLOWLIST
    if name in {"git", "uv"}:
        allowed |= _NETWORK_ALLOWLIST
    if name == "uv":
        allowed |= _UV_ALLOWLIST
    result: dict[str, str] = {}
    for key, value in source.items():
        normalized = key.upper()
        if normalized in allowed or (name == "uv" and _INDEX_CREDENTIAL.fullmatch(normalized)):
            result[key if os.name != "nt" else normalized] = value
    return name, result


def isolated_environment(
    base: Mapping[str, str] | None = None,
    *,
    cwd: Path | None = None,
    excluded_roots: Sequence[Path] = (),
    executable: Path | None = None,
) -> dict[str, str]:
    """
    Build an isolated child environment without loading dotenv files.

    Only Git and uv receive network configuration. Only uv receives index
    credentials and download policies. No tool privileges are granted by default.

    Parameters
    ----------
    base : Mapping[str, str] or None, optional
        Environment snapshot; use the current environment when omitted.
    cwd : Path or None, optional
        Working directory excluded from executable search.
    excluded_roots : Sequence[Path], optional
        Untrusted directory trees excluded from executable search.
    executable : Path or None, optional
        Absolute path of the trusted program selected by the installer.

    Returns
    -------
    dict[str, str]
        Allowlisted network, OS and uv settings with fixed isolation flags.
    """
    source = os.environ if base is None else base
    name, result = _allowed_environment(source, executable)
    path_key = next((key for key in result if key.upper() == "PATH"), "PATH")
    result[path_key] = _trusted_path(result.get(path_key, ""), cwd or Path.cwd(), excluded_roots)
    if name == "uv":
        result.update({"UV_NO_CONFIG": "1", "UV_NO_PROGRESS": "1", "UV_COLOR": "never"})
    result.update(
        {
            "PYTHONNOUSERSITE": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUTF8": "1",
            "NO_COLOR": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_ALLOW_PROTOCOL": "https",
            # A fixed official URL must not be rewritten by global Git config;
            # globally registered smudge filters must not execute template code.
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            # Do not run a globally configured Git template hook during git init.
            "GIT_CONFIG_COUNT": "5",
            "GIT_CONFIG_KEY_0": "core.hooksPath",
            "GIT_CONFIG_VALUE_0": os.devnull,
            "GIT_CONFIG_KEY_1": "init.templateDir",
            "GIT_CONFIG_VALUE_1": "",
            "GIT_CONFIG_KEY_2": "http.followRedirects",
            "GIT_CONFIG_VALUE_2": "false",
            "GIT_CONFIG_KEY_3": "http.sslVerify",
            "GIT_CONFIG_VALUE_3": "true",
            "GIT_CONFIG_KEY_4": "fetch.fsckObjects",
            "GIT_CONFIG_VALUE_4": "true",
        }
    )
    return result


def _resolve_candidate(
    candidate: Path, current_directory: Path, roots: Sequence[Path]
) -> Path | None:
    """
    Check the resolved binary against local paths and excluded roots.

    Parameters
    ----------
    candidate : Path
        Potential executable in a trusted search directory.
    current_directory : Path
        Resolved working directory excluded from lookup.
    roots : Sequence[Path]
        Resolved directory trees barred from providing executables.

    Returns
    -------
    Path or None
        Verified absolute file path, or None when the candidate is not allowed.
    """
    if not candidate.is_file():
        return None
    resolved = candidate.resolve()
    if resolved.parent == current_directory or any(_within(resolved, root) for root in roots):
        return None
    if os.name == "nt" or os.access(resolved, os.X_OK):
        return resolved
    return None


def resolve_executable(
    name: str,
    cwd: Path,
    *,
    path: str | None = None,
    excluded_roots: Sequence[Path] = (),
) -> Path | None:
    """
    Search absolute PATH entries, never cwd or a downloaded skeleton.

    Unlike shutil.which on Windows, this never prepends the current directory.
    A symlink whose target enters an excluded root is also rejected.

    Parameters
    ----------
    name : str
        Simple executable name without directory separators.
    cwd : Path
        Current directory excluded from lookup.
    path : str or None, optional
        Explicit search path; use the inherited PATH when omitted.
    excluded_roots : Sequence[Path], optional
        Untrusted directory trees excluded from lookup.

    Returns
    -------
    Path or None
        Resolved executable path, or None when no trusted candidate exists.

    Raises
    ------
    ValueError
        If the executable name includes a directory component.
    """
    if Path(name).name != name or "/" in name or "\\" in name:
        raise ValueError(MESSAGES["executable_name_invalid"])
    source_path = path if path is not None else os.environ.get("PATH", "")
    current_directory = cwd.resolve()
    roots = [root.resolve() for root in excluded_roots]
    extensions = (".exe", ".com", ".cmd", ".bat") if os.name == "nt" else ("",)
    names = [name] if Path(name).suffix else [name + suffix for suffix in extensions]
    for directory in _trusted_path(source_path, cwd, excluded_roots).split(os.pathsep):
        if not directory:
            continue
        for filename in names:
            match = _resolve_candidate(Path(directory, filename), current_directory, roots)
            if match is not None:
                return match
    return None


class _WindowsJob:
    """
    Own Windows descendants independently of their process leader.
    """

    def __init__(self, process: subprocess.Popen[str]) -> None:
        """
        Assign a suspended child to a private job with bounded lifetime.

        Parameters
        ----------
        process : subprocess.Popen[str]
            Newly created suspended process owned by the runner.

        Returns
        -------
        None
            Initialize the instance for subsequent operations.

        Raises
        ------
        OSError
            If Windows job creation, configuration or assignment fails.
        """
        from ctypes import wintypes

        class BasicLimits(ctypes.Structure):
            """
            Represent the native basic job limits structure.
            """

            _fields_ = [
                ("process_time", ctypes.c_int64),
                ("job_time", ctypes.c_int64),
                ("flags", wintypes.DWORD),
                ("minimum_working_set", ctypes.c_size_t),
                ("maximum_working_set", ctypes.c_size_t),
                ("active_processes", wintypes.DWORD),
                ("affinity", ctypes.c_size_t),
                ("priority", wintypes.DWORD),
                ("scheduling", wintypes.DWORD),
            ]

        class Iocounters(ctypes.Structure):
            """
            Represent native job input and output counters.
            """

            _fields_ = [
                (name, ctypes.c_uint64)
                for name in ("reads", "writes", "other", "read_bytes", "write_bytes", "other_bytes")
            ]

        class ExtendedLimits(ctypes.Structure):
            """
            Combine native job lifetime and resource limits.
            """

            _fields_ = [
                ("basic", BasicLimits),
                ("io", Iocounters),
                ("process_memory", ctypes.c_size_t),
                ("job_memory", ctypes.c_size_t),
                ("peak_process_memory", ctypes.c_size_t),
                ("peak_job_memory", ctypes.c_size_t),
            ]

        windows_library = getattr(ctypes, "WinDLL", None)
        if windows_library is None:
            raise OSError(MESSAGES["windows_api_unavailable"])
        self.kernel = windows_library("kernel32", use_last_error=True)
        self.kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        self.kernel.CreateJobObjectW.restype = wintypes.HANDLE
        self.kernel.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        self.kernel.SetInformationJobObject.restype = wintypes.BOOL
        self.kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self.kernel.AssignProcessToJobObject.restype = wintypes.BOOL
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel.CloseHandle.restype = wintypes.BOOL
        self.handle = self.kernel.CreateJobObjectW(None, None)
        self.limits = ExtendedLimits()
        self.limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if (
            not self.handle
            or not self.kernel.SetInformationJobObject(
                self.handle, 9, ctypes.byref(self.limits), ctypes.sizeof(self.limits)
            )
            or not self.kernel.AssignProcessToJobObject(
                self.handle, int(getattr(process, "_handle", 0))
            )
        ):
            if self.handle:
                self.kernel.CloseHandle(self.handle)
            self.handle = None
            raise OSError(MESSAGES["windows_process_isolation_failed"])

    def close(self) -> None:
        """
        Release the job and terminate its owned descendants.

        Returns
        -------
        None
            Release the job handle if it is still open.
        """
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


def _resume_windows_process(process: subprocess.Popen[str]) -> None:
    """
    Resume the sole primary thread of our newly created suspended process.

    Popen closes the CreateProcess thread handle. Toolhelp obtains its thread ID;
    GetProcessIdOfThread verifies ownership before resuming. No process code runs
    until its job has already been assigned, eliminating the child-spawn race.

    Parameters
    ----------
    process : subprocess.Popen[str]
        Newly created child already assigned to the runner's private job.

    Returns
    -------
    None
        Allow execution after the child belongs to the job object.

    Raises
    ------
    OSError
        If the sole owned primary thread cannot be verified and resumed.
    """
    from ctypes import wintypes

    class ThreadEntry(ctypes.Structure):
        """
        Represent an entry in a native thread snapshot.
        """

        _fields_ = [
            ("size", wintypes.DWORD),
            ("usage", wintypes.DWORD),
            ("thread_id", wintypes.DWORD),
            ("owner_pid", wintypes.DWORD),
            ("base_priority", wintypes.LONG),
            ("delta_priority", wintypes.LONG),
            ("flags", wintypes.DWORD),
        ]

    windows_library = getattr(ctypes, "WinDLL", None)
    if windows_library is None:
        raise OSError(MESSAGES["windows_api_unavailable"])
    kernel = windows_library("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.Thread32First.argtypes = [wintypes.HANDLE, ctypes.POINTER(ThreadEntry)]
    kernel.Thread32First.restype = wintypes.BOOL
    kernel.Thread32Next.argtypes = [wintypes.HANDLE, ctypes.POINTER(ThreadEntry)]
    kernel.Thread32Next.restype = wintypes.BOOL
    kernel.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenThread.restype = wintypes.HANDLE
    kernel.GetProcessIdOfThread.argtypes = [wintypes.HANDLE]
    kernel.GetProcessIdOfThread.restype = wintypes.DWORD
    kernel.ResumeThread.argtypes = [wintypes.HANDLE]
    kernel.ResumeThread.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    snapshot = kernel.CreateToolhelp32Snapshot(0x00000004, 0)  # TH32CS_SNAPTHREAD
    if not snapshot or snapshot == ctypes.c_void_p(-1).value:
        raise OSError(MESSAGES["windows_threads_enumeration_failed"])
    identifiers: list[int] = []
    try:
        entry = ThreadEntry()
        entry.size = ctypes.sizeof(entry)
        present = kernel.Thread32First(snapshot, ctypes.byref(entry))
        while present:
            if entry.owner_pid == process.pid:
                identifiers.append(entry.thread_id)
            entry.size = ctypes.sizeof(entry)
            present = kernel.Thread32Next(snapshot, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(snapshot)
    if len(identifiers) != 1:
        raise OSError(MESSAGES["windows_primary_thread_missing"])
    thread = kernel.OpenThread(0x0802, False, identifiers[0])
    if not thread:
        raise OSError(MESSAGES["windows_thread_open_failed"])
    try:
        if kernel.GetProcessIdOfThread(thread) != process.pid or kernel.ResumeThread(thread) != 1:
            raise OSError(MESSAGES["windows_thread_resume_failed"])
    finally:
        kernel.CloseHandle(thread)


@contextmanager
def _defer_spawn_interrupt() -> Generator[None]:
    """
    Defer Ctrl+C until the newly spawned process has an owned lifetime.

    Yields
    ------
    None
        Guarded spawn interval with the previous signal handler preserved.

    Raises
    ------
    KeyboardInterrupt
        After ownership is established if Ctrl+C arrived during spawning.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous = signal.getsignal(signal.SIGINT)
    interrupted = False

    def remember_interrupt(_signum: int, _frame: object) -> None:
        """
        Record an interrupt without interrupting child ownership setup.

        Parameters
        ----------
        _signum : int
            Delivered interrupt signal number.
        _frame : object
            Interpreter frame supplied by the signal machinery.

        Returns
        -------
        None
            Defer interruption until the new child can be stopped safely.
        """
        nonlocal interrupted
        interrupted = True

    signal.signal(signal.SIGINT, remember_interrupt)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)
        if interrupted:
            raise KeyboardInterrupt


class Runner:
    """
    Capture tools without exposing their output, and reap owned children.
    """

    def __init__(
        self,
        *,
        environ: Mapping[str, str] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        """
        Snapshot the environment used to prepare isolated child processes.

        Parameters
        ----------
        environ : Mapping[str, str] or None, optional
            Environment snapshot; use the current environment when omitted.
        cancel_event : threading.Event or None, optional
            Signal from the interactive terminal to stop the worker's native tools.

        Returns
        -------
        None
            Initialize the instance for subsequent operations.
        """
        self.environ = dict(os.environ if environ is None else environ)
        self._cancel_event = cancel_event

    def _checkCancelled(self) -> None:
        """
        Stop this operation and any later launches once the user cancels.

        Returns
        -------
        None
            Allow execution to continue while cancellation is unset.

        Raises
        ------
        Cancelled
            If cancellation was requested by the interactive session.
        """
        if self._cancel_event is not None and self._cancel_event.is_set():
            raise Cancelled(MESSAGES["process_cancelled"])

    def _communicate(self, process: subprocess.Popen[str], timeout: float) -> tuple[str, str]:
        """
        Drain both pipes while observing cancellation under one fixed timeout.

        Parameters
        ----------
        process : subprocess.Popen[str]
            Running child with captured standard output and error streams.
        timeout : float
            Total number of seconds allowed for both streams to finish.

        Returns
        -------
        tuple[str, str]
            Captured standard output and standard error, respectively.

        Raises
        ------
        Cancelled
            If the user interrupts the running command.
        subprocess.TimeoutExpired
            If the command exceeds the total time limit.
        """
        if self._cancel_event is None:
            return process.communicate(timeout=timeout)

        deadline = time.monotonic() + timeout
        while True:
            self._checkCancelled()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(process.args, timeout)
            try:
                # communicate retains the captured output across timed retries.
                streams = process.communicate(timeout=min(remaining, 0.1))
            except subprocess.TimeoutExpired:
                continue
            self._checkCancelled()
            return streams

    def run(
        self,
        argv: Sequence[str | Path],
        *,
        cwd: Path,
        timeout: float = 300,
        env: Mapping[str, str] | None = None,
        check: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        """
        Run a native process and capture output for internal parsing.

        Parameters
        ----------
        argv : Sequence[str or Path]
            Separate arguments beginning with an absolute native executable.
        cwd : Path
            Explicit existing working directory.
        timeout : float, optional
            Maximum execution time in seconds.
        env : Mapping[str, str] or None, optional
            Explicit trusted overrides applied after environment isolation.
        check : bool, optional
            Raise an error when the child exits unsuccessfully.

        Returns
        -------
        subprocess.CompletedProcess[str]
            Captured result whose output must not be displayed without review.

        Raises
        ------
        ProcessError
            If startup, child ownership, timeout or checked execution fails.
        Cancelled
            If the user interrupts the operation.
        ValueError
            If the arguments, directory or timeout are invalid.
        """
        return self._run(argv, cwd=cwd, timeout=timeout, env=env, check=check)

    @staticmethod
    def _validateCommand(
        argv: Sequence[str | Path], cwd: Path, timeout: float
    ) -> tuple[list[str], Path, Path]:
        """
        Validate process arguments, executable path, working directory and timeout.

        Parameters
        ----------
        argv : Sequence[str or Path]
            Argument vector starting with the absolute executable path.
        cwd : Path
            Required working directory for the child.
        timeout : float
            Maximum runtime in seconds.

        Returns
        -------
        tuple[list[str], Path, Path]
            String arguments, executable and canonical working directory.

        Raises
        ------
        ValueError
            If arguments, working directory or timeout are invalid.
        ProcessError
            If the executable is relative or a shell wrapper.
        """
        if isinstance(argv, (str, bytes)) or not argv:
            raise ValueError(MESSAGES["process_arguments_invalid"])
        arguments = [str(argument) for argument in argv]
        if any("\x00" in argument for argument in arguments):
            raise ValueError(MESSAGES["process_arguments_null"])
        executable = Path(arguments[0])
        if not executable.is_absolute() or executable.suffix.lower() in {".cmd", ".bat"}:
            raise ProcessError(MESSAGES["process_executable_invalid"])
        working_directory = Path(cwd).resolve(strict=True)
        if not working_directory.is_dir() or timeout <= 0:
            raise ValueError(MESSAGES["process_working_directory_invalid"])
        return arguments, executable, working_directory

    def _run(
        self,
        argv: Sequence[str | Path],
        *,
        cwd: Path,
        timeout: float,
        env: Mapping[str, str] | None = None,
        check: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        """
        Execute a child and close its controlled process group.

        Parameters
        ----------
        argv : Sequence[str or Path]
            Separate native process arguments.
        cwd : Path
            Explicit existing working directory.
        timeout : float
            Maximum execution time in seconds.
        env : Mapping[str, str] or None, optional
            Trusted environment overrides.
        check : bool, optional
            Reject unsuccessful child exit codes.

        Returns
        -------
        subprocess.CompletedProcess[str]
            Captured child result for internal use.

        Raises
        ------
        ProcessError
            If the process cannot complete within its controlled lifetime.
        Cancelled
            If the user interrupts process setup or execution.
        ValueError
            If the supplied arguments, directory or timeout are invalid.
        """
        arguments, executable, working_directory = self._validateCommand(argv, cwd, timeout)
        environment = isolated_environment(
            self.environ,
            cwd=working_directory,
            excluded_roots=(working_directory,),
            executable=executable,
        )
        if env:
            # Explicit overrides are controlled by the caller, never inherited.
            environment.update(env)
        process: subprocess.Popen[str] | None = None
        job: _WindowsJob | None = None
        try:
            with _defer_spawn_interrupt():
                self._checkCancelled()
                try:
                    process = subprocess.Popen(
                        arguments,
                        cwd=str(working_directory),
                        env=environment,
                        shell=False,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        start_new_session=os.name != "nt",
                        creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                        | 0x00000004
                        if os.name == "nt"
                        else 0,
                    )
                except OSError:
                    raise ProcessError(MESSAGES["process_start_failed"]) from None
                if os.name == "nt":
                    try:
                        job = _WindowsJob(process)
                        self._checkCancelled()
                        _resume_windows_process(process)
                    except OSError:
                        self._stop(process, job)
                        raise ProcessError(MESSAGES["process_group_failed"]) from None
            try:
                stdout, stderr = self._communicate(process, timeout)
            except subprocess.TimeoutExpired:
                self._stop(process, job)
                raise ProcessError(MESSAGES["process_timeout"].format(timeout=timeout)) from None
            result = subprocess.CompletedProcess(arguments, process.returncode, stdout, stderr)
            if check and result.returncode:
                raise ProcessError(MESSAGES["process_exit_failed"].format(code=result.returncode))
            return result
        except KeyboardInterrupt, Cancelled:
            if process is not None:
                self._stop(process, job)
            raise Cancelled(MESSAGES["process_cancelled"]) from None
        finally:
            if job is not None:
                job.close()

    @staticmethod
    def _stop(process: subprocess.Popen[str], job: _WindowsJob | None) -> None:
        """
        Terminate owned children and wait for their controlled leader.

        Parameters
        ----------
        process : subprocess.Popen[str]
            Child process created by this runner.
        job : _WindowsJob or None
            Windows descendant ownership handle, when available.

        Returns
        -------
        None
            Release the owned process group and reap the leader.
        """
        if os.name == "nt":
            if job is not None:
                job.close()
            elif process.poll() is None:
                # Absolute OS executable, own live PID only, never an image name.
                system_root = os.environ.get("SYSTEMROOT", r"C:\Windows")
                taskkill = Path(system_root) / "System32" / "taskkill.exe"
                try:
                    subprocess.run(
                        [str(taskkill), "/PID", str(process.pid), "/T", "/F"],
                        cwd=system_root,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        shell=False,
                        timeout=10,
                        check=False,
                    )
                except OSError, subprocess.TimeoutExpired:
                    process.kill()
        else:
            kill_group = getattr(os, "killpg", None)
            if kill_group is None:
                process.kill()
                process.wait(timeout=5)
                return
            with suppress(ProcessLookupError):
                kill_group(process.pid, signal.SIGTERM)
            with suppress(subprocess.TimeoutExpired):
                process.wait(timeout=2)
            # The leader may have exited while descendants still own pipes.
            with suppress(ProcessLookupError):
                kill_group(process.pid, getattr(signal, "SIGKILL", signal.SIGTERM))
        try:
            process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
