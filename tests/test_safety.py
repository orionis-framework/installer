"""
Exercise the installer trust boundary before the first uv or application command.
"""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from orionis_installer.configuration import configure_pyproject
from orionis_installer.exceptions import CompatibilityError, ProcessError, ValidationError
from orionis_installer.models import STACKS, InstallationPlan, SkeletonSource, Stack
from orionis_installer.skeleton import (
    clone_skeleton,
    publish,
    staging_destination,
    validate_tree,
)


def _checkout(root: Path) -> None:
    """
    Write a minimal, valid application tree in the owned test directory.

    Parameters
    ----------
    root : Path
        Existing directory in which to create the test checkout.

    Returns
    -------
    None
        Create empty files for bootstrap, the CLI and project metadata.
    """
    (root / "bootstrap").mkdir()
    for file in ("bootstrap/app.py", "reactor", ".gitignore", "pyproject.toml"):
        (root / file).touch()


@pytest.mark.parametrize(
    "name", [".env", ".venv", "uv.lock", "uv.toml", ".gitmodules", ".npmrc", "node_modules"]
)
def test_untrusted_runtime_files(tmp_path: Path, name: str) -> None:
    """
    Prevent a downloaded checkout from bringing in runtime state or tool overrides.

    Parameters
    ----------
    tmp_path : Path
        Root of the disposable application checkout.
    name : str
        Runtime file or tool configuration to insert before validation.

    Returns
    -------
    None
        Verify that checkout validation rejects the injected file.
    """
    _checkout(tmp_path)
    (tmp_path / name).touch()
    with pytest.raises(CompatibilityError):
        validate_tree(tmp_path)


def test_external_hardlink(tmp_path: Path) -> None:
    """
    Reject hard links to files outside the staging directory.

    Parameters
    ----------
    tmp_path : Path
        Parent of the staged application and external file.

    Returns
    -------
    None
        Verify that validation fails and the original file retains its contents.
    """
    existing = tmp_path / "existing"
    existing.write_bytes(b"keep")
    with staging_destination(tmp_path / "demo") as staging:
        _checkout(staging)
        (staging / "config.py").hardlink_to(existing)
        with pytest.raises(CompatibilityError):
            validate_tree(staging)
    assert existing.read_bytes() == b"keep"


def test_concurrent_file_preserved(tmp_path: Path) -> None:
    """
    Stop if a file appears inside the destination during publication, even on POSIX.

    Parameters
    ----------
    tmp_path : Path
        Parent of the staging and destination directories.

    Returns
    -------
    None
        Verify that publication fails and preserves the competing file.
    """
    destination = tmp_path / "demo"

    def concurrent_file() -> None:
        """
        Simulate a file created after the installer reserves the destination directory.

        Returns
        -------
        None
            Write a recognizable marker to the competing file.
        """
        (destination / "reactor").write_bytes(b"preserve")

    with staging_destination(destination) as staging:
        _checkout(staging)
        with pytest.raises(ValidationError):
            publish(staging, destination, on_created=concurrent_file)
    assert (destination / "reactor").read_bytes() == b"preserve"


@pytest.mark.parametrize(
    "repository,branch",
    [
        ("https://example.org/orionis-framework/skeleton", "blank_1.x"),
        (STACKS[Stack.BLANK].repository, "unregistered_1.x"),
    ],
)
def test_refuse_unknown_source(tmp_path: Path, repository: str, branch: str) -> None:
    """
    Reject unregistered repository and branch combinations before starting Git.

    Parameters
    ----------
    tmp_path : Path
        Proposed checkout directory.
    repository : str
        Candidate repository URL.
    branch : str
        Candidate skeleton branch.

    Returns
    -------
    None
        Check that validation stops before the runner calls Git.
    """
    runner = Mock()
    source = SkeletonSource(repository, branch, "Other", "Test only")
    with pytest.raises(ValidationError):
        clone_skeleton(tmp_path, tmp_path / "git", runner, source=source)
    runner.run.assert_not_called()


@pytest.mark.parametrize(
    "case",
    ["tag", "branch", "revision", "remote", "symlink", "submodule", "empty", "valid"],
)
def test_checkout_provenance(tmp_path: Path, case: str) -> None:
    """
    Require branch identity, matching remote commit and regular Git index modes.

    Parameters
    ----------
    tmp_path : Path
        Root of the simulated Git checkout.
    case : str
        Branch, revision or index condition returned by the Git probe.

    Returns
    -------
    None
        Check the selected revision and retain Git metadata on failed verification.
    """
    runner = Mock()
    _checkout(tmp_path)
    (tmp_path / ".git").mkdir()
    branch = "master" if case == "branch" else "blank_1.x"
    revision = "a" * (39 if case == "revision" else 40)
    remote = "b" * 40 if case == "remote" else revision
    mode = {"symlink": "120000", "submodule": "160000"}.get(case, "100755")
    entry = "" if case == "empty" else f"{mode} {revision} 0\treactor\0"
    runner.run.side_effect = [
        None,
        ProcessError("detached")
        if case == "tag"
        else SimpleNamespace(stdout=f"refs/heads/{branch}\n"),
        SimpleNamespace(stdout=f"{revision}\n{remote}\n"),
        SimpleNamespace(stdout=entry),
    ]
    git = tmp_path / "git"
    if case == "valid":
        assert clone_skeleton(tmp_path, git, runner) == revision
        assert not (tmp_path / ".git").exists()
        commands = [call.args[0] for call in runner.run.call_args_list]
        assert {"--no-tags", "--no-recurse-submodules", "core.symlinks=false"} <= set(commands[0])
        assert commands[2][-1] == "refs/remotes/origin/blank_1.x"
        assert commands[3][1:] == ["ls-files", "--stage", "-z"]
    else:
        with pytest.raises(CompatibilityError):
            clone_skeleton(tmp_path, git, runner)
        assert (tmp_path / ".git").exists()


@pytest.mark.parametrize(
    "extra",
    [
        '[tool.uv.sources]\nthing = {path = "../local"}',
        '[[tool.uv.index]]\nurl = "https://example.org/simple"',
        '[tool.uv]\nfind-links = ["../files"]',
        '[build-system]\nrequires = ["package"]',
        '[dependency-groups]\ndev = ["tool @ file:///local"]',
        '[project.optional-dependencies]\nextra = ["tool @ https://example.org/tool.whl"]',
        "[dependency-groups]\ndev = 1",
    ],
)
def test_refuse_resolver_redirects(tmp_path: Path, extra: str) -> None:
    """
    Refuse sources and build settings before writing anything to the checkout.

    Parameters
    ----------
    tmp_path : Path
        Directory containing the sample project manifest.
    extra : str
        TOML fragment containing unsupported settings or dependencies.

    Returns
    -------
    None
        Check that the original manifest stays intact and no interpreter pin is created.
    """
    manifest = tmp_path / "pyproject.toml"
    original = '[project]\nrequires-python=">=3.14"\ndependencies=["orionis>=1.24.0"]\n' + extra
    manifest.write_text(original, encoding="utf-8")
    with pytest.raises(CompatibilityError):
        configure_pyproject(tmp_path, InstallationPlan("demo", tmp_path))
    assert manifest.read_text(encoding="utf-8") == original
    assert not (tmp_path / ".python-version").exists()
