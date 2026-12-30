"""
Verify official Inertia branch selection from the CLI through the clone request.
"""

from pathlib import Path
from typing import cast
from unittest.mock import Mock, patch
import pytest
from typer.testing import CliRunner
from orionis_installer.cli import _NewCommand, _build_plan, _prompt_application, app
from orionis_installer.configuration import configure_environment, configure_pyproject, read_env
from orionis_installer.exceptions import ProcessError, ValidationError
from orionis_installer.models import (
    INERTIA_SOURCES,
    SKELETONS,
    STACKS,
    Frontend,
    InstallationPlan,
    Stack,
)

BRANCHES = {
    Frontend.VUE: "inertia_1.x",
    Frontend.REACT: "inertia_react_1.x",
    Frontend.SVELTE: "inertia_svelte_1.x",
}


def test_official_catalog(tmp_path: Path) -> None:
    """
    Resolve ten distinct official branches and preserve the two CLI defaults.

    Parameters
    ----------
    tmp_path : Path
        Destination used to construct the installation plan.

    Returns
    -------
    None
        Check that all ten branches share one repository and retain Blank and Vue as defaults.
    """
    default = InstallationPlan("site", tmp_path)
    assert default.stack is Stack.BLANK
    assert default.frontend is None
    vue = InstallationPlan("site", tmp_path, stack=Stack.INERTIA)
    assert vue.frontend is Frontend.VUE
    assert vue.source is STACKS[Stack.INERTIA] is INERTIA_SOURCES[Frontend.VUE]
    assert set(INERTIA_SOURCES) == set(Frontend) == set(BRANCHES)
    sources = {*STACKS.values(), *INERTIA_SOURCES.values()}
    assert len({source.branch for source in sources}) == len(SKELETONS) == 10
    assert set(SKELETONS.values()) == sources
    assert {source.repository for source in sources} == {
        "https://github.com/orionis-framework/skeleton"
    }


@pytest.mark.parametrize("frontend", list(Frontend))
def test_frontend_sources(tmp_path: Path, frontend: Frontend) -> None:
    """
    Select only the registered branch and reject a missing catalog entry.

    Parameters
    ----------
    tmp_path : Path
        Destination used to construct the installation plan.
    frontend : Frontend
        Inertia client selected from the official catalog.

    Returns
    -------
    None
        Check the branch mapping and reject plans with no matching catalog entry.
    """
    plan = InstallationPlan("site", tmp_path, stack=Stack.INERTIA, frontend=frontend)
    assert plan.source is INERTIA_SOURCES[frontend]
    assert plan.source.branch == BRANCHES[frontend]
    with patch.dict(INERTIA_SOURCES):
        del INERTIA_SOURCES[frontend]
        with pytest.raises(ValidationError):
            InstallationPlan("site", tmp_path, stack=Stack.INERTIA, frontend=frontend)


@pytest.mark.parametrize("stack", [stack for stack in Stack if stack != Stack.INERTIA])
def test_reject_other_stacks(tmp_path: Path, stack: Stack) -> None:
    """
    Reject a frontend that would override a non-Inertia branch.

    Parameters
    ----------
    tmp_path : Path
        Destination used to construct the installation plan.
    stack : Stack
        Stack without an Inertia client.

    Returns
    -------
    None
        Verify that the plan rejects React for the supplied stack.
    """
    with pytest.raises(ValidationError):
        InstallationPlan("site", tmp_path, stack=stack, frontend=Frontend.REACT)


@pytest.mark.parametrize("frontend", ["react", "inertia_react_1.x", "../master", "--mirror"])
def test_reject_raw_frontend(tmp_path: Path, frontend: str) -> None:
    """
    Require typed frontend values even for direct Python callers.

    Parameters
    ----------
    tmp_path : Path
        Destination used to construct the installation plan.
    frontend : str
        Raw string supplied in place of a frontend enum member.

    Returns
    -------
    None
        Verify that the plan rejects an untyped value before resolving a branch.
    """
    # Keep the raw input unchanged to exercise the constructor's runtime validation.
    raw = cast(Frontend, frontend)
    with pytest.raises(ValidationError):
        InstallationPlan("site", tmp_path, stack=Stack.INERTIA, frontend=raw)


@pytest.mark.parametrize("frontend", [None, *Frontend])
def test_cli_clones_only_selected_branch(tmp_path: Path, frontend: Frontend | None) -> None:
    """
    Fail a clone at the process boundary to verify selection, cleanup and no fallback.

    Parameters
    ----------
    tmp_path : Path
        Parent of the proposed application directory.
    frontend : Frontend or None
        Requested adapter, or None to test the Vue default.

    Returns
    -------
    None
        Check the single clone request, error report and removal of staging files.
    """
    expected = frontend or Frontend.VUE
    destination = tmp_path / "site"
    args = ["new", "site", "--stack", "inertia", "--path", str(destination), "--no-interaction"]
    if frontend is not None:
        args.extend(["--frontend", frontend.value.upper()])
    with (
        patch("orionis_installer.cli.check_prerequisites"),
        patch("orionis_installer.cli.Runner") as runner,
    ):
        run = runner.return_value.run
        run.side_effect = ProcessError("Clone unavailable")
        result = CliRunner().invoke(app, args)
    assert result.exit_code == 1, result.output
    run.assert_called_once()
    argv = run.call_args.args[0]
    assert "clone" in argv
    assert argv[argv.index("--branch") + 1] == BRANCHES[expected]
    assert INERTIA_SOURCES[expected].repository in argv
    assert expected.value.title() in result.output
    assert BRANCHES[expected] in result.output
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "args",
    [
        ["--frontend", "svelte"],
        ["--stack", "master", "--frontend", "react"],
        ["--stack", "inertia", "--frontend", "inertia_react_1.x"],
        ["--stack", "inertia", "--frontend", "../master"],
        ["--stack", "inertia", "--frontend=--mirror"],
        ["--stack", "inertia_svelte_1.x"],
    ],
)
def test_invalid_cli_selection(tmp_path: Path, args: list[str]) -> None:
    """
    Reject unknown or conflicting options before touching the network or destination.

    Parameters
    ----------
    tmp_path : Path
        Parent of the proposed application directory.
    args : list[str]
        Invalid combination of stack and frontend options.

    Returns
    -------
    None
        Check the usage error and verify that no subprocess or file was created.
    """
    with (
        patch("orionis_installer.cli.check_prerequisites") as prerequisites,
        patch("orionis_installer.cli.Runner") as runner,
    ):
        result = CliRunner().invoke(
            app, ["new", "site", "--path", str(tmp_path / "site"), "--no-interaction", *args]
        )
    assert result.exit_code == 2, result.output
    prerequisites.assert_not_called()
    runner.assert_not_called()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("frontend", list(Frontend))
def test_interactive_frontend_choice(frontend: Frontend) -> None:
    """
    Display all three frontends after selecting Inertia and honor the chosen branch.

    Parameters
    ----------
    frontend : Frontend
        Adapter returned by the simulated frontend selector.

    Returns
    -------
    None
        Check the menu order, default and resulting source branch.
    """
    ui = Mock()
    ui.select.side_effect = ["inertia", frontend.value]
    with patch("orionis_installer.cli._run_new"):
        command = _NewCommand(
            context=Mock(), name="site", description="Demo", author_name="", author_email=""
        )
    _prompt_application(command, ui)
    assert ui.select.call_args.args[1:] == (
        [("vue", "Vue"), ("react", "React"), ("svelte", "Svelte")],
        "vue",
    )
    plan = _build_plan(command)
    assert plan.frontend is frontend
    assert plan.source.branch == BRANCHES[frontend]


@pytest.mark.parametrize("adapter", list(Frontend))
def test_inertia_runtime_contract(tmp_path: Path, adapter: Frontend) -> None:
    """
    Require the supported runtime and keep branch-specific entry defaults in the skeleton.

    Parameters
    ----------
    tmp_path : Path
        Project containing the sample manifest and reference environment.
    adapter : Frontend
        Inertia client selected from the official catalog.

    Returns
    -------
    None
        Check the framework version bounds and absence of local client overrides.
    """
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname="demo"\nrequires-python=">=3.14"\ndependencies=["orionis>=1.18.0"]\n',
        encoding="utf-8",
    )
    (tmp_path / ".env.reference").write_text("APP_NAME=demo\nAPP_KEY=\n", encoding="utf-8")
    plan = InstallationPlan("workspace", tmp_path, stack=Stack.INERTIA, frontend=adapter)
    specifier = configure_pyproject(tmp_path, plan).specifier
    assert "1.23.9" not in specifier
    assert "1.24.0" in specifier
    assert "2.0.0" not in specifier
    configure_environment(tmp_path, plan)
    settings = read_env(tmp_path / ".env")
    assert "INERTIA_DEV_ORIGIN" not in settings
    assert "INERTIA_CLIENT_PATH" not in settings
    assert "INERTIA_ENTRY" not in settings


def test_decline_before_prerequisites(tmp_path: Path) -> None:
    """
    Stop before checking prerequisites when the user declines the installation.

    Parameters
    ----------
    tmp_path : Path
        Parent of the proposed application directory.

    Returns
    -------
    None
        Check the successful exit and untouched destination after declining.
    """
    with (
        patch("orionis_installer.cli.UI"),
        patch("orionis_installer.ui.wizard.Wizard") as interface,
        patch("orionis_installer.cli._prompt_application"),
        patch("orionis_installer.cli._prompt_services"),
        patch("orionis_installer.cli.check_prerequisites") as prerequisites,
        patch("orionis_installer.cli.Runner") as runner,
    ):
        interface.return_value.run.side_effect = lambda job: job()
        interface.return_value.confirm.return_value = False
        result = CliRunner().invoke(app, ["new", "site", "--path", str(tmp_path / "site")])
    assert result.exit_code == 0, result.output
    interface.return_value.summary.assert_called_once()
    interface.return_value.confirm.assert_called_once()
    prerequisites.assert_not_called()
    runner.assert_not_called()
    assert not list(tmp_path.iterdir())
