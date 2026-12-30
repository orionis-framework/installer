"""
Check prerequisite failures and managed interpreter selection without installing Python.
"""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from orionis_installer.exceptions import PrerequisiteError, ProcessError
from orionis_installer.prerequisites import check_prerequisites, verify_python


@pytest.mark.parametrize(
    "probe", ["invalid json", "null", "[3, 14]", '[3, 13, 9, "final"]', '[3, 14, 0, "beta"]']
)
def test_reject_unstable_or_invalid_interpreter(tmp_path: Path, probe: str) -> None:
    """
    Accept only the supported stable interpreter after probing it in isolation.

    Parameters
    ----------
    tmp_path : Path
        Working directory for the simulated Python executable.
    probe : str
        Output supplied by the interpreter version probe.

    Returns
    -------
    None
        Check that the isolated probe rejects unsupported or malformed results.
    """
    runner = Mock()
    runner.run.return_value.stdout = probe
    with pytest.raises(PrerequisiteError):
        verify_python(runner, tmp_path / "python", cwd=tmp_path)
    assert runner.run.call_args.args[0][1:4] == ["-I", "-B", "-c"]


@pytest.mark.parametrize("case", ["custom", "uv", "git", "uv.cmd", "git.bat"])
def test_refuse_missing_tools_and_wrappers(tmp_path: Path, case: str) -> None:
    """
    Reject missing executables, shell wrappers and redirected uv configuration.

    Parameters
    ----------
    tmp_path : Path
        Parent of the simulated prerequisite executables.
    case : str
        Missing tool, wrapper or configuration override to simulate.

    Returns
    -------
    None
        Check that validation stops before the runner launches a command.
    """
    env = {"UV_CONFIG_FILE": "external.toml"} if case == "custom" else {}
    runner = Mock()
    tools = [
        None if case == name else tmp_path / (case if case.startswith(name + ".") else name)
        for name in ("uv", "git")
    ]
    with (
        patch("orionis_installer.prerequisites.resolve_executable", side_effect=tools),
        pytest.raises(PrerequisiteError),
    ):
        check_prerequisites(runner, cwd=tmp_path, environ=env)
    runner.run.assert_not_called()


@pytest.mark.parametrize(
    "case",
    ["offline", "disabled", "missing", "relative", "working_tree", "venv", "failed", "install"],
)
def test_python_discovery_policy(tmp_path: Path, case: str) -> None:
    """
    Respect offline policy and reject local interpreters before executing project code.

    Parameters
    ----------
    tmp_path : Path
        Parent of the application and simulated managed runtime.
    case : str
        Discovery result or download policy to exercise.

    Returns
    -------
    None
        Check discovery commands, download policy and cleanup of the probe directory.
    """
    env = {"offline": {"UV_OFFLINE": "true"}, "disabled": {"UV_PYTHON_DOWNLOADS": "never"}}.get(
        case, {}
    )
    cwd = tmp_path / "work"
    cwd.mkdir()
    runtime = {
        "relative": Path("python"),
        "working_tree": cwd / "python",
        "venv": cwd / ".venv" / "bin" / "python",
    }.get(case, tmp_path / "managed" / "python")
    if runtime.is_absolute():
        runtime.parent.mkdir(parents=True, exist_ok=True)
        runtime.touch()
    unavailable = SimpleNamespace(returncode=1)
    found = SimpleNamespace(returncode=0, stdout=str(runtime))
    runner, announce = Mock(), Mock()
    responses: list[SimpleNamespace | ProcessError | None] = [None, None]
    if case in {"relative", "working_tree", "venv"}:
        responses.append(found)
    else:
        responses.append(unavailable)
    if case == "failed":
        responses.append(ProcessError("private diagnostic"))
    if case in {"missing", "install"}:
        responses.extend([None, unavailable if case == "missing" else found])
    if case == "install":
        responses.append(SimpleNamespace(stdout='[3, 14, 6, "final"]'))
    runner.run.side_effect = responses
    with patch(
        "orionis_installer.prerequisites.resolve_executable",
        side_effect=[tmp_path / "uv", tmp_path / "git"],
    ):
        if case == "install":
            result = check_prerequisites(runner, cwd=cwd, environ=env, announce=announce)
            assert result.python == runtime.resolve()
            assert result.python_version == "3.14.6"
        else:
            with pytest.raises(PrerequisiteError) as error:
                check_prerequisites(runner, cwd=cwd, environ=env, announce=announce)
            assert "private diagnostic" not in str(error.value)
    calls = runner.run.call_args_list
    assert len(calls) == len(responses)
    assert calls[2].kwargs["cwd"] != cwd
    assert not calls[2].kwargs["cwd"].exists()
    assert calls[2].args[0][-2:] == ["--no-project", "--no-python-downloads"]
    if case in {"failed", "missing", "install"}:
        announce.assert_called_once()
        assert calls[3].args[0][-2:] == ["--no-bin", "--no-registry"]
    else:
        announce.assert_not_called()


def test_failed_tool_probe_redacts_details(tmp_path: Path) -> None:
    """
    Keep a failed native version probe out of terminal diagnostics.

    Parameters
    ----------
    tmp_path : Path
        Directory containing the simulated uv and Git executables.

    Returns
    -------
    None
        Verify that the first probe failure hides private subprocess output.
    """
    runner = Mock()
    runner.run.side_effect = ProcessError("private output")
    with (
        patch(
            "orionis_installer.prerequisites.resolve_executable",
            side_effect=[tmp_path / "uv", tmp_path / "git"],
        ),
        pytest.raises(PrerequisiteError) as error,
    ):
        check_prerequisites(runner, cwd=tmp_path, environ={})
    assert "private output" not in str(error.value)
    runner.run.assert_called_once()
