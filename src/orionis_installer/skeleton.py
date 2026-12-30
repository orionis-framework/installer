"""
Fetch, validate and publish an official template through an owned staging directory.
"""

import json
import os
import re
import shutil
import stat
import tempfile
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from orionis_installer.exceptions import (
    Cancelled,
    CompatibilityError,
    ProcessError,
    ValidationError,
)
from orionis_installer.messages import MESSAGES
from orionis_installer.models import (
    DEFAULT_STACK,
    SKELETONS,
    STACKS,
    Frontend,
    SkeletonSource,
)
from orionis_installer.processes import Runner
from orionis_installer.validation import is_redirect, validate_destination

WINDOWS_LOCK_ATTEMPTS = 5
_CLIENT_MANIFESTS = ("package.json", "package-lock.json", "tsconfig.json", "vite.config.ts")
_CLIENT_PAGES = (
    "Error",
    "ForgotPassword",
    "Home",
    "Login",
    "Profile",
    "Register",
    "ResetPassword",
    "Roles",
    "Users",
    "VerifyEmail",
    "Welcome",
)


def wait_for_windows_lock(error: PermissionError, attempt: int) -> None:
    """
    Wait before retrying a native Windows lock or re-raise a persistent error.

    Parameters
    ----------
    error : PermissionError
        Failed operation's native access, sharing or lock violation.
    attempt : int
        Zero-based index of the failed attempt within the shared retry budget.

    Returns
    -------
    None
        Return control to the caller for another attempt.

    Raises
    ------
    PermissionError
        If the error is unrelated to Windows locks or the retry budget is exhausted.
    """
    if getattr(error, "winerror", None) not in {5, 32, 33} or attempt >= WINDOWS_LOCK_ATTEMPTS - 1:
        raise error
    time.sleep(0.1 * 2**attempt)


def _walk_error(error: OSError) -> None:
    """
    Fail closed when a directory cannot be inspected before use or removal.

    Parameters
    ----------
    error : OSError
        Original error raised while traversing the owned directory.

    Returns
    -------
    None
        Stop traversal by propagating the original exception.

    Raises
    ------
    OSError
        Propagate the filesystem error without skipping the inaccessible entry.
    """
    raise error


def validate_tree(root: Path, *, configured: bool = False) -> None:
    """
    Validate required skeleton files and reject filesystem redirections.

    Parameters
    ----------
    root : Path
        Owned clone or configured staging directory.
    configured : bool, optional
        Allow the generated dotenv file after configuration.

    Returns
    -------
    None
        Accept a complete template without filesystem redirects.

    Raises
    ------
    CompatibilityError
        If required files are absent or runtime files and redirects are unsafe.
    """
    if is_redirect(root):
        raise CompatibilityError(MESSAGES["staging_redirect"])
    for current, dirs, files in os.walk(root, followlinks=False, onerror=_walk_error):
        for name in (*dirs, *files):
            entry = Path(current) / name
            if is_redirect(entry):
                raise CompatibilityError(MESSAGES["skeleton_redirect"])
            info = entry.lstat()
            if not stat.S_ISDIR(info.st_mode) and (
                not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            ):
                raise CompatibilityError(MESSAGES["skeleton_file_unsafe"])
    required = (
        "pyproject.toml",
        "reactor",
        "bootstrap/app.py",
        ".gitignore",
    )
    if any(not (root / name).is_file() for name in required):
        raise CompatibilityError(MESSAGES["skeleton_files_missing"])
    forbidden = {".venv", ".npmrc", "uv.toml", ".gitmodules", "node_modules"}
    if not configured:
        forbidden.update((".env", "uv.lock"))
    if any((root / name).exists() for name in forbidden):
        raise CompatibilityError(MESSAGES["skeleton_runtime_distributed"])


def _remove_readonly(function: Callable[..., object], path: str, error: BaseException) -> None:
    """
    Retry an owned-tree deletion after removing a read-only file flag.

    Parameters
    ----------
    function : Callable[..., object]
        Deletion callback supplied by shutil.rmtree.
    path : str
        Owned file whose permissions blocked deletion.
    error : BaseException
        Original deletion error.

    Returns
    -------
    None
        Complete removal of the previously read-only entry.

    Raises
    ------
    BaseException
        If the original error was unrelated to file permissions.
    """
    # Called only by rmtree on a previously validated, owned directory.
    if not isinstance(error, PermissionError):
        raise error
    os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    function(path)


def remove_owned_tree(root: Path, *, identity: tuple[int, int] | None = None) -> None:
    """
    Remove an owned tree after verifying identity and redirect safety.

    Parameters
    ----------
    root : Path
        Owned directory to remove if it still exists.
    identity : tuple[int, int] or None, optional
        Expected device and inode pair from directory creation.

    Returns
    -------
    None
        Release the verified staging directory and its contents.

    Raises
    ------
    ValidationError
        If the directory was replaced or contains filesystem redirects.
    OSError
        If an owned file cannot be removed safely.
    """
    if not root.exists():
        return
    if is_redirect(root):
        raise ValidationError(MESSAGES["cleanup_staging_redirect"])
    info = root.lstat()
    if identity is not None and (info.st_dev, info.st_ino) != identity:
        raise ValidationError(MESSAGES["cleanup_staging_replaced"])
    for current, dirs, files in os.walk(root, followlinks=False, onerror=_walk_error):
        for name in (*dirs, *files):
            node = Path(current) / name
            if is_redirect(node):
                raise ValidationError(MESSAGES["cleanup_tree_redirect"])
    shutil.rmtree(root, onexc=_remove_readonly)


def _client_files(frontend: Frontend) -> tuple[str, ...]:
    """
    List only the files owned by an official frontend adapter.

    Parameters
    ----------
    frontend : Frontend
        Adapter whose entry point and pages are required.

    Returns
    -------
    tuple[str, ...]
        Project-relative paths shared by the template and the destination.
    """
    extension = {Frontend.VUE: "vue", Frontend.REACT: "tsx", Frontend.SVELTE: "svelte"}[frontend]
    entry = "app.tsx" if frontend == Frontend.REACT else "app.ts"
    return (
        *_CLIENT_MANIFESTS,
        f"resources/js/{entry}",
        f"resources/js/Components/Icon.{extension}",
        f"resources/js/Components/AccountField.{extension}",
        f"resources/js/Components/NewPasswordFields.{extension}",
        f"resources/js/Layouts/AppLayout.{extension}",
        *(f"resources/js/Pages/{page}.{extension}" for page in _CLIENT_PAGES),
    )


def _pinned_packages(direct: dict, packages: dict) -> bool:
    """
    Compare direct npm dependencies with their locked registry tarballs.

    Parameters
    ----------
    direct : dict
        Combined runtime and development dependency pins.
    packages : dict
        Entries in the npm lockfile indexed by installation path.

    Returns
    -------
    bool
        Whether every package is pinned to its expected version and tarball.
    """
    for name, version in direct.items():
        entry = packages.get(f"node_modules/{name}")
        if not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+\.\d+", version):
            return False
        tarball = f"{name.rsplit('/', 1)[-1]}-{version}.tgz"
        if (
            not isinstance(entry, dict)
            or entry.get("version") != version
            or entry.get("resolved") != f"https://registry.npmjs.org/{name}/-/{tarball}"
        ):
            return False
    return True


def _registry_entries(packages: dict) -> bool:
    """
    Check the registry origin and integrity attributes for all locked dependencies.

    Parameters
    ----------
    packages : dict
        Direct and transitive dependencies in package-lock.json.

    Returns
    -------
    bool
        Whether every non-root entry is a registry package with a SHA-512 digest.
    """
    for path, item in packages.items():
        if not path:
            continue
        if not isinstance(item, dict) or item.get("link"):
            return False
        url, digest = item.get("resolved"), item.get("integrity")
        if (
            not isinstance(url, str)
            or not url.startswith("https://registry.npmjs.org/")
            or not isinstance(digest, str)
            or not re.fullmatch(r"sha512-[A-Za-z0-9+/]{86}==", digest)
        ):
            return False
    return True


def _locked_packages(package: dict, lock: dict, frontend: Frontend) -> bool:
    """
    Match the selected adapter and the registry dependencies in both npm manifests.

    Parameters
    ----------
    package : dict
        Parsed package.json from the selected Inertia template.
    lock : dict
        Parsed package-lock.json from the same template.
    frontend : Frontend
        Adapter whose entry point and dependencies must match the branch.

    Returns
    -------
    bool
        Whether both manifests describe the same supported frontend dependencies.
    """
    if lock.get("lockfileVersion") != 3 or not isinstance(lock.get("packages"), dict):
        return False
    packages = lock["packages"]
    root = packages.get("")
    if not isinstance(root, dict) or package.get("private") is not True:
        return False
    for key in ("dependencies", "devDependencies"):
        if not isinstance(package.get(key), dict) or root.get(key) != package[key]:
            return False
    adapters = {
        Frontend.VUE: "@inertiajs/vue3",
        Frontend.REACT: "@inertiajs/react",
        Frontend.SVELTE: "@inertiajs/svelte",
    }
    dependencies = package["dependencies"]
    dev = package["devDependencies"]
    plugin = "@orionis-framework/vite-plugin"
    scripts = package.get("scripts", {})
    if (
        frontend.value not in dependencies
        or set(adapters.values()).intersection(dependencies) != {adapters[frontend]}
        or plugin not in dev
        or set(dependencies).intersection(dev)
        or not isinstance(scripts, dict)
        or set(scripts) - {"build", "build:ssr", "dev", "check"}
        or {"workspaces", "overrides", "optionalDependencies"}.intersection(package)
    ):
        return False
    if not _pinned_packages(dependencies | dev, packages):
        return False
    return _registry_entries(packages)


def validate_inertia_client(staging: Path, frontend: Frontend) -> None:
    """
    Check a branch's native client without editing files or running JavaScript.

    Parameters
    ----------
    staging : Path
        Owned checkout from the selected official branch.
    frontend : Frontend
        Expected Inertia adapter and TypeScript entry point.

    Returns
    -------
    None
        Accept the verified frontend files without changing them.

    Raises
    ------
    CompatibilityError
        If the client is incomplete, mixed or inconsistent with its npm lock.
    """
    validate_tree(staging)
    required = (
        *_client_files(frontend),
        "config/inertia.py",
        "resources/css/app.css",
        "resources/css/orionis.svg",
        "resources/js/ui.ts",
        "resources/views/app.html",
    )
    error = MESSAGES["inertia_client_invalid"]
    if not all((staging / name).is_file() for name in required):
        raise CompatibilityError(error)
    other_entries = {
        name for other in Frontend if other != frontend for name in _client_files(other)
    }.difference(required)
    if any((staging / name).exists() for name in other_entries):
        raise CompatibilityError(error)
    try:
        package = json.loads((staging / "package.json").read_bytes())
        lock = json.loads((staging / "package-lock.json").read_bytes())
    except (ValueError, RecursionError) as exc:
        raise CompatibilityError(error) from exc
    if (
        not isinstance(package, dict)
        or not isinstance(lock, dict)
        or not _locked_packages(package, lock, frontend)
    ):
        raise CompatibilityError(error)


def _cancelled_cleanup_message(
    cancellation: Cancelled | KeyboardInterrupt,
    cleanup_error: ValidationError | OSError,
    staging: Path | None,
) -> str:
    """
    Describe a cancellation interrupted by a staging cleanup failure.

    Parameters
    ----------
    cancellation : Cancelled or KeyboardInterrupt
        Interruption that triggered cleanup.
    cleanup_error : ValidationError or OSError
        Failure encountered while removing staging or releasing its reservation.
    staging : Path or None
        Staging path if the installer created it before the interruption.

    Returns
    -------
    str
        Diagnostic containing the cancellation reason and a safe cleanup message.
    """
    reason = MESSAGES["installation_cancelled"]
    if isinstance(cancellation, Cancelled):
        reason = str(cancellation)
    diagnostic = MESSAGES["installation_files_failed"]
    if isinstance(cleanup_error, ValidationError):
        diagnostic = str(cleanup_error)
    return MESSAGES["cancelled_cleanup_refused"].format(
        cancellation=reason, diagnostic=diagnostic, staging=staging
    )


@contextmanager
def staging_destination(destination: Path) -> Generator[Path]:
    """
    Reserve a destination and yield its exclusively owned sibling staging.

    Parameters
    ----------
    destination : Path
        Final application directory, which must not exist.

    Yields
    ------
    Path
        Temporary sibling directory cleaned only while its identity is intact.

    Raises
    ------
    ValidationError
        If reservation, destination validation or safe cleanup is refused.
    Cancelled
        If cancellation coincides with refused staging cleanup.
    OSError
        If reservation or controlled filesystem operations fail.
    """
    validate_destination(destination)
    lock = destination.parent / f".{destination.name}.orionis-install.lock"
    try:
        descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise ValidationError(MESSAGES["destination_reserved"]) from exc
    staging: Path | None = None
    staging_identity: tuple[int, int] | None = None
    lock_identity = os.fstat(descriptor)
    active_error: BaseException | None = None
    try:
        os.close(descriptor)
        # Recheck under reservation, including an unrelated creator racing us.
        validate_destination(destination)
        staging = Path(
            tempfile.mkdtemp(prefix=f".{destination.name}.orionis-", dir=destination.parent)
        )
        info = staging.lstat()
        staging_identity = (info.st_dev, info.st_ino)
        yield staging
    except BaseException as exc:
        active_error = exc
        raise
    finally:
        try:
            try:
                if staging is not None:
                    remove_owned_tree(staging, identity=staging_identity)
            finally:
                # Release our reservation even when unsafe staging must be preserved.
                if (
                    lock.exists()
                    and not is_redirect(lock)
                    and lock.stat().st_ino == lock_identity.st_ino
                    and lock.stat().st_dev == lock_identity.st_dev
                ):
                    lock.unlink()
        except (ValidationError, OSError) as cleanup_error:
            if isinstance(active_error, (Cancelled, KeyboardInterrupt)):
                message = _cancelled_cleanup_message(active_error, cleanup_error, staging)
                raise Cancelled(message) from None
            raise


def _publish_entry(child: Path, destination: Path, identity: tuple[int, int]) -> None:
    """
    Move one staging entry and recheck controlled paths before every attempt.

    Parameters
    ----------
    child : Path
        Entry inside the owned staging directory.
    destination : Path
        Exclusively created directory receiving the entry.
    identity : tuple[int, int]
        Expected device and inode of the destination.

    Returns
    -------
    None
        Place the entry at its final path after verifying ownership.

    Raises
    ------
    ValidationError
        If the destination was replaced or an ancestor redirects the move.
    CompatibilityError
        If the staging entry is a filesystem redirect.
    OSError
        If the move fails or the Windows lock retry budget is exhausted.
    """
    for attempt in range(WINDOWS_LOCK_ATTEMPTS):
        info = destination.lstat()
        if is_redirect(destination) or (info.st_dev, info.st_ino) != identity:
            raise ValidationError(MESSAGES["publication_destination_replaced"])
        if any(is_redirect(ancestor) for ancestor in destination.parents):
            raise ValidationError(MESSAGES["publication_ancestor_redirect"])
        if is_redirect(child):
            raise CompatibilityError(MESSAGES["publication_staging_redirect"])
        target = destination / child.name
        if os.path.lexists(target):
            raise ValidationError(MESSAGES["destination_race"])
        try:
            child.rename(target)
        except PermissionError as exc:
            wait_for_windows_lock(exc, attempt)
        else:
            return


def publish(
    staging: Path, destination: Path, *, on_created: Callable[[], None] | None = None
) -> None:
    """
    Publish configured staging while retrying transient Windows locks.

    Parameters
    ----------
    staging : Path
        Validated owned directory whose content will be moved.
    destination : Path
        Final application path, which must not already exist.
    on_created : Callable[[], None] or None, optional
        Callback invoked after the final directory is created.

    Returns
    -------
    None
        Make the configured project available at the requested destination.

    Raises
    ------
    ValidationError
        If the final path appears concurrently or a controlled path is replaced.
    CompatibilityError
        If staging fails the skeleton or redirect contract.
    OSError
        If publication fails after bounded retries; published files remain recoverable.
    """
    validate_destination(destination)
    validate_tree(staging, configured=True)
    try:
        destination.mkdir(mode=0o700)
    except FileExistsError as exc:
        raise ValidationError(MESSAGES["destination_race"]) from exc
    info = destination.lstat()
    identity = (info.st_dev, info.st_ino)
    if on_created:
        on_created()
    # Publication may be partial on I/O failure. Preserve the exclusively created directory.
    for child in staging.iterdir():
        _publish_entry(child, destination, identity)


def clone_skeleton(
    staging: Path, git: Path, runner: Runner, *, source: SkeletonSource | None = None
) -> str:
    """
    Clone the selected stack's exact branch and preserve its provenance SHA.

    Parameters
    ----------
    staging : Path
        Empty owned sibling directory receiving the clone.
    git : Path
        Trusted native Git executable.
    runner : Runner
        Process component exposing the isolated run interface.
    source : SkeletonSource or None, optional
        Catalog source to clone, defaulting to the Blank stack.

    Returns
    -------
    str
        Verified 40-character SHA captured before removing the clone's .git.

    Raises
    ------
    CompatibilityError
        If the downloaded tree, checked-out branch, or revision violates the contract.
    ProcessError
        If cloning the selected branch or reading its revision fails.
    """
    source = STACKS[DEFAULT_STACK] if source is None else source
    if source not in SKELETONS.values():
        raise ValidationError(MESSAGES["skeleton_source_invalid"])
    runner.run(
        [
            git,
            "clone",
            "--depth",
            "1",
            "--single-branch",
            "--branch",
            source.branch,
            "--no-recurse-submodules",
            "--no-tags",
            "--config",
            "core.symlinks=false",
            "--",
            source.repository,
            staging,
        ],
        cwd=staging.parent,
        timeout=180,
    )
    validate_tree(staging)
    # Git's --branch also accepts tags. Require the selected local branch before
    # recording provenance, because a tag checkout leaves HEAD detached.
    try:
        branch = runner.run(
            [git, "symbolic-ref", "--quiet", "HEAD"], cwd=staging, timeout=15
        ).stdout.strip()
    except ProcessError as exc:
        raise CompatibilityError(
            MESSAGES["source_branch_invalid"].format(branch=source.branch)
        ) from exc
    if branch != f"refs/heads/{source.branch}":
        raise CompatibilityError(MESSAGES["source_branch_invalid"].format(branch=source.branch))
    revisions = runner.run(
        [git, "rev-parse", "HEAD", f"refs/remotes/origin/{source.branch}"],
        cwd=staging,
        timeout=15,
    ).stdout.splitlines()
    if (
        len(revisions) != 2
        or revisions[0] != revisions[1]
        or not re.fullmatch(r"[0-9a-f]{40}", revisions[0])
    ):
        raise CompatibilityError(MESSAGES["skeleton_revision_invalid"])
    # Inspect index modes even when Git has materialized symlinks as plain files.
    modes = (
        runner.run([git, "ls-files", "--stage", "-z"], cwd=staging, timeout=15)
        .stdout.rstrip("\0")
        .split("\0")
    )
    if any(not entry.startswith(("100644 ", "100755 ")) for entry in modes):
        raise CompatibilityError(MESSAGES["skeleton_file_unsafe"])
    remove_owned_tree(staging / ".git")
    return revisions[0]
