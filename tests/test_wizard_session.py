"""
Drive the real alternate-screen application with a pipe and a recording terminal.
"""

import asyncio
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

import pytest
from prompt_toolkit.application import Application, create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from orionis_installer.cli import _NewCommand, _interactive
from orionis_installer.exceptions import Cancelled, InstallerError
from orionis_installer.models import InstallationPlan, InstallationResult, Stack, State
from orionis_installer.ui.messages import MESSAGES, STACK_CHOICES
from orionis_installer.ui.screen import Question
from orionis_installer.ui.wizard import Wizard

_CANARY = "ExamplePrivateValue"


class Terminal(DummyOutput):
    """
    Record terminal transitions and the actual text emitted by prompt-toolkit.
    """

    def __init__(self) -> None:
        """
        Prepare the terminal to record writes and screen transitions.

        Returns
        -------
        None
            Start with empty recordings and no captured password field.
        """
        self.transitions: list[str] = []
        self.writes: list[str] = []
        self.password_field: Question | None = None

    def enter_alternate_screen(self) -> None:
        """
        Record each switch away from the user's terminal.

        Returns
        -------
        None
            Append the entry event to the transition log.
        """
        self.transitions.append("enter")

    def quit_alternate_screen(self) -> None:
        """
        Record each restoration of the original terminal.

        Returns
        -------
        None
            Append the exit event to the transition log.
        """
        self.transitions.append("leave")

    def write(self, data: str) -> None:
        """
        Collect all rendered text, including raw writes.

        Parameters
        ----------
        data : str
            Text fragment sent to the simulated terminal.

        Returns
        -------
        None
            Append the fragment to the recorded output.
        """
        self.writes.append(data)

    write_raw = write


@contextmanager
def _session(*script: tuple[str, str | None]) -> Generator[tuple[Wizard, Terminal]]:
    """
    Deliver each scripted reply only after the expected page appears.

    Parameters
    ----------
    *script : tuple[str, str or None]
        Page name and reply for each step, with None closing the input pipe.

    Yields
    ------
    tuple[Wizard, Terminal]
        Wizard bound to the input pipe and the terminal recording its output.

    Raises
    ------
    AssertionError
        If the session stalls, misses input or fails to restore the terminal.
    """
    remaining = list(script)
    terminal = Terminal()
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=terminal):
        wizard = Wizard(values={})
        guard: asyncio.TimerHandle | None = None
        timed_out = False

        def abort() -> None:
            """
            Wake the worker even if a regression leaves the session awaiting input.

            Returns
            -------
            None
                Record the timeout and send the cancellation shortcut.
            """
            nonlocal timed_out
            timed_out = True
            wizard.handle("c-c")

        def respond(app: Application[InstallationResult | None]) -> None:
            """
            Synchronize keystrokes with the actual rendered frame on the UI thread.

            Parameters
            ----------
            app : Application[InstallationResult or None]
                Application that just finished rendering a frame.

            Returns
            -------
            None
                Send the matching reply or close the input pipe on the requested page.
            """
            nonlocal guard
            if guard is None:
                guard = asyncio.get_running_loop().call_later(8, abort)
            if app.is_done or not remaining:
                return
            screen = wizard.screen
            field = screen.question
            page = "result" if screen.result else f"stage-{screen.stage}"
            if field is not None:
                page = field.key
                if field.password and field.text == _CANARY:
                    terminal.password_field = field
                    page = "masked"
            if page == remaining[0][0]:
                data = remaining.pop(0)[1]
                if data is None:
                    pipe.close()
                else:
                    pipe.send_text(data)

        wizard.app.after_render += respond
        try:
            yield wizard, terminal
        finally:
            if guard is not None:
                guard.cancel()
            assert not timed_out, "The session stopped responding"
            assert not remaining, "The session exited before consuming all replies"
            assert terminal.transitions == ["enter", "leave"]
            assert not wizard.app.is_running
            assert wizard._pending is None


def test_single_screen_until_result_dismissal(tmp_path: Path) -> None:
    """
    Retain the same screen across choices, editing, review, setup and dismissal.

    Parameters
    ----------
    tmp_path : Path
        Parent of the proposed application directory.

    Returns
    -------
    None
        Check the completed result and verify that no application was written.
    """
    with _session(
        ("stack", "1\r"),
        ("name", "atlas\r"),
        ("review", "y\r"),
        ("setup", "n\r"),
        ("result", "\r"),
    ) as (wizard, terminal):

        def job() -> InstallationResult:
            """
            Run the worker's blocking questions and return a synthetic result.

            Returns
            -------
            InstallationResult
                Simulated successful installation of the selected application.
            """
            stack = wizard.select(MESSAGES["stack"], STACK_CHOICES, "blank")
            name = wizard.text(MESSAGES["name"], "orionis-app")
            assert (stack, name) == ("master", "atlas")
            plan = InstallationPlan(name, tmp_path / name, stack=Stack(stack))
            wizard.summary(plan)
            assert wizard.confirm(MESSAGES["confirm"], False)
            wizard.begin()
            wizard.section(MESSAGES["section_setup"])
            assert not wizard.confirm(MESSAGES["git"], True)
            return InstallationResult(plan, creation=State.COMPLETED, published=True)

        result = wizard.run(job)
        assert result is not None
        assert result.plan.name == "atlas"
        assert MESSAGES["ready"] in "".join(terminal.writes)
        assert not result.plan.path.exists()


@pytest.mark.parametrize(
    ("label", "accept"),
    [("Database password", True), ("Database password", False), (MESSAGES["name"], True)],
)
def test_password_never_reaches_output_or_history(label: str, accept: bool) -> None:
    """
    Paint the filled password before submitting or cancelling and check its disposal.

    Parameters
    ----------
    label : str
        Prompt label, including a label shared with a public field.
    accept : bool
        Whether to submit the secret or cancel the prompt.

    Returns
    -------
    None
        Check the output, draft history and cleared password buffer.
    """
    with _session(("input", _CANARY), ("masked", "\r" if accept else "\x03")) as (
        wizard,
        terminal,
    ):

        def job() -> None:
            """
            Ask for a private value without writing any configuration.

            Returns
            -------
            None
                Check the accepted password without retaining it in the application state.

            Raises
            ------
            Cancelled
                If the scripted reply interrupts the password prompt.
            """
            wizard.begin()
            assert wizard.text(label, password=True) == _CANARY

        if accept:
            assert wizard.run(job) is None
        else:
            with pytest.raises(Cancelled):
                wizard.run(job)
        assert terminal.password_field is not None
        assert terminal.password_field.text == ""
        assert _CANARY not in "".join(terminal.writes)
        assert _CANARY not in repr((wizard.screen, wizard._history, wizard._drafts))


def test_restore_terminal_after_input_closes() -> None:
    """
    Release the waiting worker and restore the terminal when the input pipe closes.

    Returns
    -------
    None
        Check the worker completion signal and the absence of a partial reply.
    """
    with _session(("name", None)) as (wizard, _):
        finished = Event()
        answers: list[str] = []

        def job() -> None:
            """
            Wait for the answer without providing a default.

            Returns
            -------
            None
                Signal worker completion even when input ends during the prompt.
            """
            try:
                answers.append(wizard.text(MESSAGES["name"]))
            finally:
                finished.set()

        with pytest.raises(EOFError):
            wizard.run(job)
        assert finished.is_set()
        assert not answers
        assert wizard.cancel_event.is_set()


def test_restore_terminal_after_worker_failure() -> None:
    """
    Propagate a worker failure and restore the terminal after a prompt.

    Returns
    -------
    None
        Verify the propagated exception and the final terminal state.
    """
    with _session(("name", "atlas\r")) as (wizard, _):

        def job() -> None:
            """
            Raise an installation error after input has already been processed.

            Returns
            -------
            None
                The worker exits by raising a controlled exception.

            Raises
            ------
            InstallerError
                After the application name has been submitted.
            """
            wizard.text(MESSAGES["name"])
            raise InstallerError("Controlled failure")

        with pytest.raises(InstallerError, match="Controlled failure"):
            wizard.run(job)


def test_cancel_active_installation() -> None:
    """
    Let the UI cancel a blocked worker and wait for its cancellation to propagate.

    Returns
    -------
    None
        Verify that cancellation stops progress at the active stage.
    """
    with _session(("stage-1", "\x03")) as (wizard, _):

        def job() -> None:
            """
            Wait on the same event as the process runner during a live step.

            Returns
            -------
            None
                The worker stops before the next stage can begin.

            Raises
            ------
            Cancelled
                When the next progress update observes the cancellation signal.
            """
            wizard.begin()
            with wizard.progress() as progress:
                progress.step("Preparing application")
                assert wizard.cancel_event.wait(5)
                progress.step("Must not run")

        with pytest.raises(Cancelled):
            wizard.run(job)
        assert wizard.screen.stopping
        assert wizard.screen.stage == 1


def test_revisit_review_and_change_stack(tmp_path: Path) -> None:
    """
    Replay CLI prompts, discard the previous adapter and preserve the edited name.

    Parameters
    ----------
    tmp_path : Path
        Parent of the proposed application directory.

    Returns
    -------
    None
        Check the revised stack and service defaults without publishing files.
    """
    with patch("orionis_installer.cli._run_new"):
        command = _NewCommand(
            context=Mock(),
            path=tmp_path / "site",
            description="Demo",
            author_name="",
            author_email="",
        )
    with (
        _session(
            ("stack", "8\r"),
            ("frontend", "2\r"),
            ("name", "demo\r"),
            ("storage", "1\r"),
            ("database", "1\r"),
            ("review", "\x1b"),
            ("database", "\x1b"),
            ("storage", "\x1b"),
            ("name", "\x1b"),
            ("frontend", "\x1b"),
            ("stack", "2\r"),
            ("name", "\r"),
            ("storage", "5\r"),
            ("default_storage", "2\r"),
            ("database", "7\r"),
            ("default_database", "2\r"),
            ("review", "n\r"),
        ) as (wizard, terminal),
        patch("orionis_installer.cli._install") as install,
    ):
        assert wizard.run(lambda: _interactive(command, wizard)) is None
        install.assert_not_called()
        assert wizard.screen.plan is not None
        plan = wizard.screen.plan
        assert plan.name == "demo"
        assert plan.stack == Stack.BLANK
        assert plan.frontend is None
        assert plan.activeStorage.value == "s3"
        assert plan.activeDatabase.value == "mysql"
        assert "inertia_react_1.x" in "".join(terminal.writes)
        assert not list(tmp_path.iterdir())


def test_explicit_cli_flags_filter_interactive_options(tmp_path: Path) -> None:
    """
    Restrict the interactive choices to those compatible with explicit CLI options.

    Parameters
    ----------
    tmp_path : Path
        Parent of the proposed application directory.

    Returns
    -------
    None
        Check the branch and active services chosen by the filtered menus.
    """
    from orionis_installer.models import Database, Frontend, Storage

    with patch("orionis_installer.cli._run_new"):
        command = _NewCommand(
            context=Mock(),
            path=tmp_path / "site",
            name="site",
            description="Demo",
            author_name="",
            author_email="",
            frontend=Frontend.SVELTE,
            default_storage=Storage.S3,
            default_database=Database.MYSQL,
        )
    with _session(("stack", "\r"), ("storage", "\r"), ("database", "\r"), ("review", "n\r")) as (
        wizard,
        _,
    ):
        wizard._initial.update(frontend="svelte", default_storage="s3", default_database="mysql")
        assert wizard.run(lambda: _interactive(command, wizard)) is None
        plan = wizard.screen.plan
        assert plan is not None
        assert plan.source.branch == "inertia_svelte_1.x"
        assert plan.storage == Storage.S3
        assert plan.database == Database.MYSQL
