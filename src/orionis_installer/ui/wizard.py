"""
Run one alternate-screen session. Only the application loop reads or paints the terminal.
"""

from __future__ import annotations

import asyncio
import sys
import threading
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from time import monotonic

from prompt_toolkit.application import Application
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.output import ColorDepth

from orionis_installer.exceptions import Cancelled, InstallerError
from orionis_installer.models import InstallationPlan, InstallationResult
from orionis_installer.ui.messages import MESSAGES
from orionis_installer.ui.screen import ACTION, Question, Screen, render
from orionis_installer.ui.theme import terminal_text

_KEYS = {
    MESSAGES[key]: key
    for key in (
        "stack",
        "frontend",
        "name",
        "description",
        "author_name",
        "author_email",
        "storage",
        "default_storage",
        "database",
        "default_database",
    )
}
_CANCEL = ("c-c", "c-d", "<sigint>")
_ENTER = ("c-m", "c-j")
_BINDINGS = (
    *_CANCEL,
    *_ENTER,
    "escape",
    "left",
    "right",
    "up",
    "down",
    "home",
    "end",
    "c-a",
    "c-e",
    "pageup",
    "pagedown",
    "c-i",
    "s-tab",
    "c-h",
    "delete",
    "c-u",
    "c-w",
    "c-k",
)
_ANSWERS = [("yes", MESSAGES["yes"]), ("no", MESSAGES["no"])]


class Previous(Exception):
    """
    Return to the last editable question while the plan is still a draft.
    """


def _erase(q: Question, key: str) -> None:
    """
    Delete a selection or the range indicated by a keyboard shortcut.

    Parameters
    ----------
    q : Question
        Current question with its editable buffer or highlighted option.
    key : str
        Normalized key received from the terminal.

    Returns
    -------
    None
        Remove the requested characters and move the cursor to the start of the range.
    """
    if q.fresh:
        q.text, q.cursor = "", 0
        return
    left = right = q.cursor
    if key == "c-h":
        left = max(0, left - 1)
    elif key == "delete":
        right += 1
    elif key == "c-u":
        left = 0
    elif key == "c-w":
        left = q.text[:left].rstrip().rfind(" ") + 1
    elif key == "c-k":
        right = len(q.text)
    q.text, q.cursor = q.text[:left] + q.text[right:], left


def _edit(q: Question, key: str, data: str) -> None:
    """
    Edit a single-line value, selecting suggested text until the first keystroke.

    Parameters
    ----------
    q : Question
        Current question, including its selection or editable buffer.
    key : str
        Normalized key name supplied by the terminal application.
    data : str
        Text received with a keystroke or bracketed paste.

    Returns
    -------
    None
        Update the field text and cursor position in place.
    """
    pos = q.cursor
    if key in ("home", "c-a"):
        q.cursor = 0
    elif key in ("end", "c-e"):
        q.cursor = len(q.text)
    elif key in ("left", "right"):
        q.cursor = max(0, min(len(q.text), pos + (1 if key == "right" else -1)))
    elif key in ("c-h", "delete", "c-u", "c-w", "c-k"):
        _erase(q, key)
    elif key in ("text", "<bracketed-paste>") and data and data.isprintable():
        if q.fresh:
            q.text, pos = "", 0
        q.text = q.text[:pos] + data + q.text[pos:]
        q.cursor = pos + len(data)
    else:
        return
    q.fresh = False


def _choose(q: Question, key: str, data: str) -> None:
    """
    Move focus without implicitly accepting shortcuts, clicks or pasted input.

    Parameters
    ----------
    q : Question
        Current question, including its selection or editable buffer.
    key : str
        Normalized key name supplied by the terminal application.
    data : str
        Text received with a keystroke or bracketed paste.

    Returns
    -------
    None
        Move the selection without accepting the highlighted option.
    """
    n = len(q.choices)
    if key == "home":
        q.selected = 0
    elif key == "end":
        q.selected = n - 1
    elif key in ("up", "left") or (key == "text" and data == "k"):
        q.selected = (q.selected - 1) % n
    elif key in ("down", "right", "c-i") or (key == "text" and data == "j"):
        q.selected = (q.selected + 1) % n
    elif key == "text" and data in "123456789" and len(data) == 1 and int(data) <= n:
        q.selected = int(data) - 1
    elif key == "text" and q.key in ("review", "setup") and data.lower() in ("y", "n"):
        q.selected = int(data.lower() == "n")


class Wizard:
    """
    Adapt the installer's synchronous questions to a single prompt-toolkit application.

    The installer owns a worker thread. Prompts wait there while the terminal stays
    responsive to navigation, resizing and cancellation on its own event loop.
    """

    def __init__(self, values: dict[str, str], *, no_color: bool = False) -> None:
        """
        Start with explicit CLI values and no implicit permission to install.

        Parameters
        ----------
        values : dict[str, str]
            Non-secret project fields supplied on the command line.
        no_color : bool
            Keep focus visible without using terminal colors.

        Returns
        -------
        None
            Initialize the instance for subsequent operations.
        """
        self.screen = Screen(question=None, values=values.copy())
        self.cancel_event = threading.Event()
        self._initial = values.copy()
        self._history: list[tuple[str, str]] = []
        self._drafts: dict[str, str] = {}
        self._position = 0
        self._plan: InstallationPlan | None = None
        self._validator: Callable[[str], object] | None = None
        self._pending: asyncio.Future[str] | None = None
        self._loop: asyncio.AbstractEventLoop
        self._no_color = no_color
        self._ascii = not (sys.stdout.encoding or "").lower().startswith("utf")
        control = FormattedTextControl(self._draw, focusable=True, show_cursor=False)
        keys = KeyBindings()
        for key in (*_BINDINGS, Keys.BracketedPaste, Keys.Any):
            keys.add(key)(self._press)
        self.app: Application[InstallationResult | None] = Application(
            layout=Layout(Window(control, wrap_lines=False, always_hide_cursor=True)),
            key_bindings=keys,
            full_screen=True,
            erase_when_done=True,
            color_depth=ColorDepth.DEPTH_1_BIT if no_color else None,
        )
        self.app.ttimeoutlen = 0.08
        self.app.timeoutlen = 0.18

    def _draw(self) -> FormattedText:
        """
        Recompute both axes on every paint, including resize notifications.

        Returns
        -------
        FormattedText
            Complete frame rendered for the latest terminal dimensions.
        """
        if self.screen.question is None and self.screen.stage < 0 and not self.screen.result:
            return FormattedText([])
        size = self.app.output.get_size()
        lines = render(self.screen, size.columns, size.rows, ascii_only=self._ascii)
        if self._no_color:
            lines = [("bold reverse" if style == ACTION else style, text) for style, text in lines]
        return FormattedText(lines)

    def _press(self, event: KeyPressEvent) -> None:
        """
        Keep all key handling on the application thread, out of the worker.

        Parameters
        ----------
        event : KeyPressEvent
            Key sequence delivered by prompt_toolkit.

        Returns
        -------
        None
            Dispatch the normalized event on the terminal thread.
        """
        raw = event.key_sequence[-1].key
        key = raw.value if isinstance(raw, Keys) else "text"
        self.handle(key, event.data)

    def handle(self, key: str, data: str = "") -> None:
        """
        Dispatch a navigation or edit event without accepting invisible controls.

        Parameters
        ----------
        key : str
            Normalized key name supplied by the terminal application.
        data : str
            Text received with a keystroke or bracketed paste.

        Returns
        -------
        None
            Apply the edit, selection, navigation or cancellation to the active session.
        """
        s = self.screen
        q = s.question
        pending = self._pending
        if s.result and key in (*_ENTER, *_CANCEL, "escape"):
            self.app.exit(result=s.result)
            return
        if key in _CANCEL or (key == "escape" and q and s.stage < 0 and not s.back):
            self._stop()
            return
        size = self.app.output.get_size()
        if size.columns < 37 or size.rows < 12 or s.stopping:
            return
        if key in ("pageup", "pagedown"):
            s.offset = min(
                s.limit,
                max(0, s.offset + (1 if key == "pagedown" else -1) * max(1, size.rows - 15)),
            )
            self.app.invalidate()
            return
        if not q or not pending or pending.done():
            return
        self._answer(q, pending, key, data)
        self.app.invalidate()

    def _answer(self, q: Question, pending: asyncio.Future[str], key: str, data: str) -> None:
        """
        Apply a keystroke to an active field or resolve the waiting prompt.

        Parameters
        ----------
        q : Question
            Current question with its editable buffer or highlighted option.
        pending : asyncio.Future[str]
            Future awaiting an answer from this question.
        key : str
            Normalized key received from the terminal.
        data : str
            Characters received from a key press or paste.

        Returns
        -------
        None
            Update the draft, request a previous question or submit a validated answer.
        """
        s = self.screen
        s.error = ""
        if key in ("escape", "s-tab") and s.back:
            pending.set_exception(Previous())
        elif key in _ENTER or (key == "c-i" and not q.choices):
            try:
                if self._validator:
                    self._validator(q.value)
            except (InstallerError, ValueError) as exc:
                s.error = terminal_text(exc)
            else:
                pending.set_result(q.value)
        elif q.choices:
            _choose(q, key, data)
        elif key == "<bracketed-paste>" and not data.isprintable():
            s.error = "Paste a single line without control characters."
        else:
            _edit(q, key, data)

    def _stop(self) -> None:
        """
        Wake any blocked prompt and ask the runner to stop its owned process group.

        Returns
        -------
        None
            Wake the waiting prompt and signal cancellation to the worker.
        """
        self.cancel_event.set()
        self.screen.stopping = True
        if self._pending and not self._pending.done():
            self._pending.set_exception(Cancelled(MESSAGES["cancelled"]))
        self.app.invalidate()

    def _check(self) -> None:
        """
        Stop before requesting input or starting another operation.

        Returns
        -------
        None
            Allow work to proceed if cancellation has not been requested.

        Raises
        ------
        Cancelled
            If the current installation has been cancelled.
        """
        if self.cancel_event.is_set():
            raise Cancelled(MESSAGES["cancelled"])

    async def _show(self, q: Question, validator: Callable[[str], object] | None) -> str:
        """
        Publish a question and discard the field buffer immediately after use.

        Parameters
        ----------
        q : Question
            Current question, including its selection or editable buffer.
        validator : Callable[[str], object] or None
            Callback that raises on invalid input before a field can be accepted.

        Returns
        -------
        str
            Accepted field value after validation on the application thread.
        """
        self._check()
        s = self.screen
        s.question = q
        s.plan = self._plan
        s.values = self._initial | dict(self._history)
        s.back = bool(self._history) and s.stage < 0
        s.offset = s.limit = 0
        s.error = ""
        self._validator = validator
        self._pending = self._loop.create_future()
        self.app.invalidate()
        try:
            return await self._pending
        finally:
            if q.password:
                q.text = ""
            self._validator = None
            self._pending = None
            if s.stage >= 0:
                s.question = None

    def _restore(self, q: Question) -> None:
        """
        Restore an earlier draft when revisiting an editable question.

        Parameters
        ----------
        q : Question
            Current question with its editable buffer or highlighted option.

        Returns
        -------
        None
            Select the previous option or mark the restored text for replacement.
        """
        previous = self._drafts[q.key]
        if q.choices:
            for index, (value, _) in enumerate(q.choices):
                if value == previous:
                    q.selected = index
        else:
            q.text, q.cursor, q.fresh = previous, len(previous), True

    def _ask(self, q: Question, validator: Callable[[str], object] | None = None) -> str:
        """
        Replay only the accepted draft prefix when navigating back before installation.

        Parameters
        ----------
        q : Question
            Current question, including its selection or editable buffer.
        validator : Callable[[str], object] or None
            Callback that raises on invalid input before a field can be accepted.

        Returns
        -------
        str
            Previously accepted draft value or the newly submitted answer.

        Raises
        ------
        Previous
            If the user returns to the previous editable field.
        Cancelled
            If the session is interrupted.
        ValueError
            If the stored answers do not match the current question order.
        """
        self._check()
        editable = q.key in _KEYS.values()
        if editable and self._position < len(self._history):
            key, value = self._history[self._position]
            if key != q.key:
                raise ValueError("Unexpected order of project fields")
            self._position += 1
            return value
        if editable and q.key in self._drafts:
            self._restore(q)
        try:
            answer = asyncio.run_coroutine_threadsafe(self._show(q, validator), self._loop).result()
        except Previous:
            if editable:
                self._drafts[q.key] = q.value
            self._history.pop()
            self._position = 0
            self._plan = None
            raise
        if editable:
            self._history.append((q.key, answer))
            self._drafts[q.key] = answer
            self._position += 1
        return answer

    def select(
        self,
        label: str,
        choices: list[tuple[str, str]],
        default: str,
        *,
        descriptions: Mapping[str, str] | None = None,
    ) -> str:
        """
        Select a stack, adapter or driver from the existing CLI catalog.

        Parameters
        ----------
        label : str
            Prompt label identifying the field or decision.
        choices : list[tuple[str, str]]
            Machine values paired with their user-facing labels.
        default : str
            Initial value offered before editing or navigation.
        descriptions : Mapping[str, str] or None
            Optional catalog hints supplied by callers of the shared selector interface.

        Returns
        -------
        str
            Machine identifier of the selected item.
        """
        key = _KEYS[label]
        if key == "stack" and self._initial.get("frontend"):
            choices = [pair for pair in choices if pair[0] == "inertia"]
            default = "inertia"
        elif key in ("storage", "database") and (driver := self._initial.get(f"default_{key}")):
            choices = [pair for pair in choices if pair[0] in (driver, "all")]
            default = driver
        selected = [value for value, _ in choices].index(default)
        return self._ask(Question(key, label, choices, selected, descriptions=descriptions))

    def text(
        self,
        label: str,
        default: str = "",
        validator: Callable[[str], object] | None = None,
        password: bool = False,
    ) -> str:
        """
        Request project metadata or private connection data outside draft history.

        Parameters
        ----------
        label : str
            Prompt label identifying the field or decision.
        default : str
            Initial value offered before editing or navigation.
        validator : Callable[[str], object] or None
            Callback that raises on invalid input before a field can be accepted.
        password : bool
            Mask the buffer and exclude the answer from project history.

        Returns
        -------
        str
            Submitted text after successful validation.
        """
        q = Question(
            "input" if password else _KEYS.get(label, "input"),
            label,
            [],
            0,
            default,
            len(default),
            password,
            bool(default),
        )
        return self._ask(q, validator)

    def confirm(self, label: str, default: bool) -> bool:
        """
        Require Enter for each explicit decision, including post-install consent.

        Parameters
        ----------
        label : str
            Prompt label identifying the field or decision.
        default : bool
            Initial value offered before editing or navigation.

        Returns
        -------
        bool
            Whether the user accepted the proposed action.
        """
        key = "review" if label == MESSAGES["confirm"] else "setup"
        return self._ask(Question(key, label, _ANSWERS, int(not default))) == "yes"

    def summary(self, plan: InstallationPlan) -> None:
        """
        Freeze the validated plan for review.

        Parameters
        ----------
        plan : InstallationPlan
            Validated project metadata, target path, template and drivers.

        Returns
        -------
        None
            Store the plan for the next confirmation prompt.
        """
        self._plan = plan

    def _update(self, message: str, phase: int | None = None) -> None:
        """
        Refresh only public diagnostics from a worker notification.

        Parameters
        ----------
        message : str
            Public installation progress text.
        phase : int or None
            Index of the new phase, or None to keep the current phase.

        Returns
        -------
        None
            Update the status line and redraw the active phase.
        """
        s = self.screen
        s.status = terminal_text(message)
        if phase is not None:
            s.question = None
            s.back = False
            s.offset = 0
            s.stage = phase
            if not phase:
                s.started = monotonic()
        self.app.invalidate()

    def message(self, value: str) -> None:
        """
        Send a sanitized phase update to the presentation loop.

        Parameters
        ----------
        value : str
            Diagnostic to display without interpreting terminal control sequences.

        Returns
        -------
        None
            Display the diagnostic through the active terminal interface.
        """
        self._loop.call_soon_threadsafe(self._update, value)

    def warning(self, value: str) -> None:
        """
        Present recoverable warnings while the result retains the original diagnostic.

        Parameters
        ----------
        value : str
            Diagnostic to display without interpreting terminal control sequences.

        Returns
        -------
        None
            Display a recoverable problem without interrupting other setup steps.
        """
        self.message(value)

    def section(self, label: str, detail: str = "") -> None:
        """
        Show the final setup phase after the application has been verified.

        Parameters
        ----------
        label : str
            Prompt label identifying the field or decision.
        detail : str
            Optional counter or prompt context.

        Returns
        -------
        None
            Switch to the finishing steps once application verification succeeds.
        """
        if label == MESSAGES["section_setup"]:
            self._loop.call_soon_threadsafe(self._update, detail, 5)

    def begin(self) -> None:
        """
        Show the prerequisite check only after the user accepts the project plan.

        Returns
        -------
        None
            Start the prerequisite phase and its elapsed-time counter.
        """
        self._check()
        self._loop.call_soon_threadsafe(self._update, "Checking Python, uv and Git…", 0)
        self._phase = 0

    @contextmanager
    def progress(self) -> Generator[Wizard]:
        """
        Keep installation progress within the same alternate screen.

        Yields
        ------
        Wizard
            Session receiving installation stage notifications.
        """
        yield self

    def step(self, message: str) -> None:
        """
        Advance only when the installer actually changes phase.

        Parameters
        ----------
        message : str
            Public installation progress text.

        Returns
        -------
        None
            Display the next phase without estimating its duration.
        """
        self._check()
        self._phase += 1
        self._loop.call_soon_threadsafe(self._update, message, self._phase)

    async def _work(self, job: Callable[[], InstallationResult | None]) -> None:
        """
        Return to the original terminal on failure, decline or final dismissal.

        Parameters
        ----------
        job : Callable[[], InstallationResult or None]
            Synchronous project creation routine executed in the worker thread.

        Returns
        -------
        None
            Deliver the result or exception to the terminal application.
        """
        self._loop = asyncio.get_running_loop()
        try:
            result = await asyncio.to_thread(job)
        except asyncio.CancelledError:
            self.cancel_event.set()
            raise
        except (Exception, KeyboardInterrupt) as exc:
            self.app.exit(exception=exc)
            return
        if result is None or self.cancel_event.is_set():
            self.app.exit(result=result)
            return
        self.screen.question = None
        self.screen.result = result
        self.screen.offset = 0
        self.app.invalidate()

    async def _refresh(self) -> None:
        """
        Animate only active work and keep idle questions free of polling redraws.

        Returns
        -------
        None
            Stop refreshing when the application cancels its background tasks.
        """
        while True:
            await asyncio.sleep(0.15)
            if self.screen.stage >= 0 and not self.screen.question and not self.screen.result:
                self.app.invalidate()

    def run(self, job: Callable[[], InstallationResult | None]) -> InstallationResult | None:
        """
        Enter the alternate buffer exactly once, restoring it on every exit path.

        Parameters
        ----------
        job : Callable[[], InstallationResult or None]
            Synchronous project creation routine executed in the worker thread.

        Returns
        -------
        InstallationResult or None
            Completed installation result, or None after a declined plan.

        Raises
        ------
        Cancelled
            If the user interrupts a pending question or operation.
        EOFError
            If the input stream closes before the interaction finishes.
        """

        def start() -> None:
            """
            Launch a single worker and the low-frequency progress animation.

            Returns
            -------
            None
                Schedule project creation and progress rendering on the running event loop.
            """
            self.app.create_background_task(self._work(job))
            self.app.create_background_task(self._refresh())

        try:
            return self.app.run(pre_run=start, set_exception_handler=False)
        finally:
            self.cancel_event.set()
