"""
Read and validate individual terminal choices and text fields.
"""

import os
from dataclasses import dataclass
from textwrap import fill
from collections.abc import Callable, Mapping
from prompt_toolkit import Application, PromptSession
from prompt_toolkit.application import get_app
from prompt_toolkit.data_structures import Point
from prompt_toolkit.document import Document
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.key_binding.key_processor import KeyPressEvent
from prompt_toolkit.layout import HSplit, Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.output import ColorDepth
from prompt_toolkit.styles import Style
from prompt_toolkit.utils import get_cwidth
from prompt_toolkit.validation import ValidationError as PromptValidationError
from prompt_toolkit.validation import Validator

from orionis_installer.exceptions import InstallerError
from orionis_installer.models import INERTIA_SOURCES, STACKS, Stack
from orionis_installer.ui.messages import (
    DATABASE_DESCRIPTIONS,
    MESSAGES,
    STORAGE_DESCRIPTIONS,
)
from orionis_installer.ui.theme import (
    BLUE,
    CYAN,
    EDGE,
    GOLD,
    INK,
    MUTED,
    PRIMARY,
    SELECT,
    terminal_text,
)

_HINT = "class:hint"
_QUESTION = "class:question"
_MARKER = "class:marker"
_NUMBER = "class:number"

PROMPT_STYLE = Style.from_dict(
    {
        "question": f"bold {CYAN}",
        "selected": f"bold bg:{SELECT}",
        "primary": f"bold {PRIMARY} bg:{CYAN}",
        "marker": f"bold {GOLD}",
        "number": CYAN,
        "edge": EDGE,
        "hint": MUTED,
        "default": GOLD,
        "branch": BLUE,
        "description": INK,
    }
)


def selector_text(
    choices: list[tuple[str, str]],
    selected: int,
    default: str,
    *,
    inline: bool = False,
    width: int = 80,
    ascii_only: bool = False,
    branches: Mapping[str, str] | None = None,
) -> FormattedText:
    """
    Render selection markers, literal captions, and the default badge.

    Parameters
    ----------
    choices : list of tuple of str
        Ordered machine values and visible captions.
    selected : int
        Index of the active choice.
    default : str
        Machine value to mark as the proposed default.
    inline : bool, optional
        Whether to arrange short confirmation choices on one line.
    width : int, optional
        Available columns for a highlighted row and its source.
    ascii_only : bool, optional
        Use portable selection markers.
    branches : Mapping of str to str or None, optional
        Exact branches for source choices on wider screens.

    Returns
    -------
    FormattedText
        Styled fragments whose selected and default states remain visible without color.
    """
    default_marker = MESSAGES["default_marker"] if width >= 26 else " *"
    fragments: list[tuple[str, str]] = []
    clean = [(value, terminal_text(label)) for value, label in choices]
    if inline:
        return _inline_choices(clean, selected, default, default_marker)
    layout = _MenuLayout(width, ascii_only, default_marker)
    column = layout.branchColumn(clean, default, branches)
    for index, (value, caption) in enumerate(clean):
        if index:
            fragments.append(("", "\n"))
        branch = terminal_text(branches.get(value, "")) if branches and column else ""
        fragments.extend(
            layout.row(index, caption, value == default, index == selected, branch, column)
        )
    return FormattedText(fragments)


def _inline_choices(
    choices: list[tuple[str, str]], selected: int, default: str, marker: str
) -> FormattedText:
    """
    Build the single-line confirmation view.

    Parameters
    ----------
    choices : list of tuple of str
        Machine values and sanitized labels in display order.
    selected : int
        Index of the focused answer.
    default : str
        Answer proposed before navigation.
    marker : str
        Text identifying the default in the available columns.

    Returns
    -------
    FormattedText
        Confirmation choices with visible selection brackets.
    """
    fragments: list[tuple[str, str]] = []
    for index, (value, caption) in enumerate(choices):
        if index:
            fragments.append(("", "  "))
        if index == selected:
            fragments.append(("class:primary", f" [{caption}] "))
        else:
            fragments.append((_HINT, f"  {caption}  "))
        if value == default:
            fragments.append(("class:default", marker))
    return FormattedText(fragments)


@dataclass(frozen=True)
class _MenuLayout:
    """
    Align selector captions and branch names within a single terminal viewport.
    """

    width: int
    ascii_only: bool
    default_marker: str

    def branchColumn(
        self, choices: list[tuple[str, str]], default: str, branches: Mapping[str, str] | None
    ) -> int:
        """
        Find a common branch position that leaves room for all choices.

        Parameters
        ----------
        choices : list of tuple of str
            Machine values and visible captions.
        default : str
            Value whose caption carries the default marker.
        branches : Mapping of str to str or None
            Branches associated with template choices.

        Returns
        -------
        int
            First branch column, or zero when the branch names cannot fit.
        """
        if not branches or not choices:
            return 0
        prefix = 3 if self.width < 32 else 7
        column = (
            prefix
            + 4
            + max(
                get_cwidth(caption) + (len(self.default_marker) if value == default else 0)
                for value, caption in choices
            )
        )
        longest = max(get_cwidth(terminal_text(branch)) for branch in branches.values())
        return column if self.width >= column + longest else 0

    def row(
        self, index: int, caption: str, default: bool, active: bool, branch: str, column: int
    ) -> list[tuple[str, str]]:
        """
        Draw one numbered choice with a marker and optional branch.

        Parameters
        ----------
        index : int
            Zero-based position in the menu.
        caption : str
            Sanitized display name.
        default : bool
            Whether this choice is the proposed value.
        active : bool
            Whether the user has focused this row.
        branch : str
            Sanitized branch label when visible.
        column : int
            Common branch position or zero to omit the branch column.

        Returns
        -------
        list of tuple of str
            Styled fragments padded to highlight the active row.
        """
        compact = self.width < 32
        focus = " class:selected" if active else ""
        marker = ">" if self.ascii_only else "❯"
        prefix = marker if active else " "
        number = f"{index + 1} " if compact else f"{index + 1:02d}  "
        fragments = [
            (_MARKER + focus, prefix if compact else f" {prefix} "),
            (_NUMBER + focus, number),
            ("class:description" + focus, caption),
        ]
        if default:
            fragments.append(("class:default" + focus, self.default_marker))
        used = sum(get_cwidth(text) for _, text in fragments)
        if column:
            fragments.append(("class:branch" + focus, " " * (column - used) + branch))
            used = column + get_cwidth(branch)
        if active:
            fragments.append(("class:selected", " " * max(0, self.width - used)))
        return fragments


class InputValidator(Validator):
    """
    Adapt pure application validation to prompt-toolkit input errors.
    """

    def __init__(self, callback: Callable[[str], object]) -> None:
        """
        Store the pure validation callback used for entered text.

        Parameters
        ----------
        callback : Callable
            Function that accepts text or raises a validation-related exception.

        Returns
        -------
        None
            Initialize the instance for subsequent operations.
        """
        self.callback = callback

    def validate(self, document: Document) -> None:
        """
        Validate input and position any failure at the end of the text.

        Parameters
        ----------
        document : Document
            Current prompt-toolkit input buffer.

        Returns
        -------
        None
            Allow the field to be submitted when validation succeeds.

        Raises
        ------
        PromptValidationError
            If the callback rejects input with InstallerError or ValueError.
        """
        try:
            self.callback(document.text)
        except (InstallerError, ValueError) as exc:
            raise PromptValidationError(
                message=terminal_text(exc), cursor_position=len(document.text)
            ) from exc


class Prompts:
    """
    Provide validated text fields and keyboard-operated choices.
    """

    def __init__(self, *, no_color: bool = False) -> None:
        """
        Store the color preference used by each prompt application.

        Parameters
        ----------
        no_color : bool, optional
            Whether prompts should use monochrome terminal rendering.

        Returns
        -------
        None
            Initialize the instance for subsequent operations.
        """
        self.no_color = no_color or "NO_COLOR" in os.environ

    @property
    def colorDepth(self) -> ColorDepth:
        """
        Choose the terminal color depth for the configured preference.

        Returns
        -------
        ColorDepth
            Monochrome depth without color, or the extended ANSI palette depth.
        """
        return ColorDepth.DEPTH_1_BIT if self.no_color else ColorDepth.DEPTH_8_BIT

    color_depth = colorDepth

    def text(
        self,
        label: str,
        default: str = "",
        validator: Callable[[str], object] | None = None,
        password: bool = False,
    ) -> str:
        """
        Read editable text with immediate validation and optional masking.

        Parameters
        ----------
        label : str
            Question displayed before the editable field.
        default : str, optional
            Initial editable text.
        validator : Callable or None, optional
            Pure callback that validates entered text before acceptance.
        password : bool, optional
            Whether to hide entered characters.

        Returns
        -------
        str
            Accepted text from the prompt session.

        Raises
        ------
        KeyboardInterrupt
            If the user cancels the input session.
        EOFError
            If input closes before a value is accepted.
        """
        session: PromptSession[str] = PromptSession(style=PROMPT_STYLE, color_depth=self.colorDepth)
        return session.prompt(
            FormattedText(
                [
                    (_QUESTION, "  " + terminal_text(label) + "\n"),
                    (
                        _HINT,
                        "  " + MESSAGES["masked_input_hint" if password else "text_hint"] + "\n",
                    ),
                    (_MARKER, "  > "),
                ]
            ),
            default=terminal_text(default),
            validator=InputValidator(validator) if validator else None,
            validate_while_typing=True,
            is_password=password,
        )

    def select(
        self,
        label: str,
        choices: list[tuple[str, str]],
        default: str,
        *,
        descriptions: Mapping[str, str] | None = None,
        inline: bool = False,
    ) -> str:
        """
        Accept a keyboard-selected value while restoring the terminal afterward.

        Parameters
        ----------
        label : str
            Question displayed above the choices.
        choices : list of tuple of str
            Ordered machine values and visible captions.
        default : str
            Machine value initially selected and visibly marked as the default.
        descriptions : Mapping of str to str or None, optional
            Contextual explanation for each value, displayed for the active choice.
        inline : bool, optional
            Whether to use compact confirmation choices with direct Y/N shortcuts.

        Returns
        -------
        str
            Machine value accepted with Enter.

        Raises
        ------
        ValueError
            If choices are empty, duplicate machine values, or omit the default.
        KeyboardInterrupt
            If the user presses Ctrl+C.
        EOFError
            If the user presses Ctrl+D.
        """
        values = [value for value, _ in choices]
        if not values or default not in values:
            raise ValueError(MESSAGES["invalid_selector"])
        if len(set(values)) != len(values):
            raise ValueError(MESSAGES["invalid_selector_duplicate"])
        branches: dict[str, str] = {}
        if label == MESSAGES["stack"]:
            branches = {stack.value: source.branch for stack, source in STACKS.items()}
            branches[Stack.INERTIA.value] = " / ".join(
                client.value.title() for client in INERTIA_SOURCES
            )
        elif label == MESSAGES["frontend"]:
            branches = {client.value: source.branch for client, source in INERTIA_SOURCES.items()}
        if descriptions is None:
            if label in (MESSAGES["storage"], MESSAGES["default_storage"]):
                descriptions = STORAGE_DESCRIPTIONS
            elif label in (MESSAGES["database"], MESSAGES["default_database"]):
                descriptions = DATABASE_DESCRIPTIONS
            else:
                descriptions = {}
        view = _Selector(
            label, choices, default, inline, values.index(default), branches, descriptions
        )
        application: Application[str] = Application(
            layout=view.layout(),
            key_bindings=view.bindings(),
            style=PROMPT_STYLE,
            color_depth=self.colorDepth,
            full_screen=False,
            erase_when_done=True,
        )
        return application.run()

    def confirm(self, label: str, default: bool) -> bool:
        """
        Convert a yes-or-no selection into an operation consent decision.

        Parameters
        ----------
        label : str
            Consent question displayed above the choices.
        default : bool
            Initial decision proposed to the user.

        Returns
        -------
        bool
            Whether the accepted choice permits the operation.

        Raises
        ------
        KeyboardInterrupt
            If the user cancels the selector.
        EOFError
            If the user closes input without selecting a decision.
        """
        return (
            self.select(
                label,
                [("yes", MESSAGES["yes"]), ("no", MESSAGES["no"])],
                "yes" if default else "no",
                inline=True,
            )
            == "yes"
        )


@dataclass
class _Selector:
    """
    Share keyboard focus and the active description across selector controls.
    """

    label: str
    choices: list[tuple[str, str]]
    default: str
    inline: bool
    selected: int
    branches: Mapping[str, str]
    descriptions: Mapping[str, str]

    def bindings(self) -> KeyBindings:
        """
        Bind navigation, explicit confirmation and cancellation to this selector.

        Returns
        -------
        KeyBindings
            Handlers that keep focus changes separate from affirmative consent.
        """
        values = [value for value, _ in self.choices]
        bindings = KeyBindings()

        @bindings.add("home")
        @bindings.add("end")
        def edge(event: KeyPressEvent) -> None:
            """
            Move focus to the first or last available choice.

            Parameters
            ----------
            event : KeyPressEvent
                Home or End key event identifying the requested boundary.

            Returns
            -------
            None
                Set focus to a boundary of the menu.
            """
            self.selected = 0 if event.key_sequence[0].key == "home" else len(values) - 1
            event.app.invalidate()

        if not self.inline:

            @bindings.add("1")
            @bindings.add("2")
            @bindings.add("3")
            @bindings.add("4")
            @bindings.add("5")
            @bindings.add("6")
            @bindings.add("7")
            @bindings.add("8")
            @bindings.add("9")
            def choose_number(event: KeyPressEvent) -> None:
                """
                Highlight an available numbered choice without accepting it.

                Parameters
                ----------
                event : KeyPressEvent
                    Number key whose one-based choice is selected before Enter.

                Returns
                -------
                None
                    Update the highlighted choice without submitting the form.
                """
                candidate = int(event.data) - 1
                if candidate < len(values):
                    self.selected = candidate
                    event.app.invalidate()

        @bindings.add("up")
        @bindings.add("left")
        @bindings.add("s-tab")
        @bindings.add("k")
        def previous(event: KeyPressEvent) -> None:
            """
            Move selection to the preceding choice with cyclic navigation.

            Parameters
            ----------
            event : KeyPressEvent
                Key event whose application must redraw the updated selection.

            Returns
            -------
            None
                Highlight the previous choice or wrap to the last one.
            """
            self.selected = (self.selected - 1) % len(values)
            event.app.invalidate()

        @bindings.add("down")
        @bindings.add("right")
        @bindings.add("j")
        @bindings.add("tab")
        def following(event: KeyPressEvent) -> None:
            """
            Move selection to the following choice with cyclic navigation.

            Parameters
            ----------
            event : KeyPressEvent
                Key event whose application must redraw the updated selection.

            Returns
            -------
            None
                Highlight the next choice or wrap to the first one.
            """
            self.selected = (self.selected + 1) % len(values)
            event.app.invalidate()

        @bindings.add("enter")
        def accept(event: KeyPressEvent) -> None:
            """
            Finish the selector with the currently selected machine value.

            Parameters
            ----------
            event : KeyPressEvent
                Enter key event providing the selector application.

            Returns
            -------
            None
                Return the selected value to the waiting application.
            """
            event.app.exit(result=values[self.selected])

        if self.inline and values == ["yes", "no"]:

            @bindings.add("y")
            @bindings.add("Y")
            @bindings.add("n")
            @bindings.add("N")
            def choose_decision(event: KeyPressEvent) -> None:
                """
                Select a confirmation shortcut and wait for explicit acceptance.

                Parameters
                ----------
                event : KeyPressEvent
                    Y or N event whose choice remains reviewable before Enter.

                Returns
                -------
                None
                    Highlight the requested answer until the user confirms it.
                """
                self.selected = 0 if event.data.lower() == "y" else 1
                event.app.invalidate()

        @bindings.add("c-c")
        def cancel(event: KeyPressEvent) -> None:
            """
            Finish the selector with a user cancellation exception.

            Parameters
            ----------
            event : KeyPressEvent
                Ctrl+C event providing the selector application.

            Returns
            -------
            None
                Signal user cancellation to the waiting application.
            """
            event.app.exit(exception=KeyboardInterrupt())

        @bindings.add("c-d")
        def eof(event: KeyPressEvent) -> None:
            """
            Finish the selector with an end-of-input exception.

            Parameters
            ----------
            event : KeyPressEvent
                Ctrl+D event providing the selector application.

            Returns
            -------
            None
                Signal closed input to the waiting application.
            """
            event.app.exit(exception=EOFError())

        return bindings

    def columns(self) -> int:
        """
        Reserve one terminal cell to avoid automatic line wrapping on resize.

        Returns
        -------
        int
            Number of writable terminal cells in a single row.
        """
        return max(1, min(104, get_app().output.get_size().columns - 1))

    def asciiOnly(self) -> bool:
        """
        Keep interactive markers portable on legacy terminals.

        Returns
        -------
        bool
            Whether the output encoding needs ASCII markers.
        """
        return not (get_app().output.encoding() or "").lower().startswith("utf")

    def title(self) -> FormattedText:
        """
        Show the active position alongside the selection question when space permits.

        Returns
        -------
        FormattedText
            Styled heading for the current question.
        """
        question = terminal_text(self.label)
        index = "" if self.inline else f"  {self.selected + 1} / {len(self.choices)}"
        space = self.columns() - get_cwidth(question + index) - 4
        if space < 3:
            return FormattedText([(_QUESTION, fill(question, self.columns()))])
        rule = "-" if self.asciiOnly() else "─"
        return FormattedText(
            [
                ("class:edge", rule * 2 + " "),
                (_QUESTION, question),
                ("class:edge", " " + rule * space),
                (_MARKER, index),
            ]
        )

    def render(self) -> FormattedText:
        """
        Render current selection markers and the visible default caption.

        Returns
        -------
        FormattedText
            Styled choice lines for the current selection state.
        """
        return selector_text(
            self.choices,
            self.selected,
            self.default,
            inline=self.inline,
            width=self.columns(),
            ascii_only=self.asciiOnly(),
            branches=self.branches,
        )

    def detail(self) -> FormattedText:
        """
        Display guidance for the currently active option.

        Returns
        -------
        FormattedText
            Sanitized contextual text with space above the navigation hint.
        """
        value = self.choices[self.selected][0]
        explanation = terminal_text(self.descriptions.get(value, ""))
        if self.label == MESSAGES["frontend"]:
            if self.columns() >= 48:
                entry = "app.tsx" if value == "react" else "app.ts"
                explanation = f"TypeScript  /  resources/js/{entry}"
            else:
                explanation = "TypeScript  /  " + self.branches.get(value, "")
        return FormattedText(
            [
                (
                    _HINT,
                    fill(
                        explanation,
                        max(3, self.columns()),
                        initial_indent="  ",
                        subsequent_indent="  ",
                    ),
                )
            ]
        )

    def navigation(self) -> FormattedText:
        """
        Reflect the actual keyboard range and keep consent separate from navigation.

        Returns
        -------
        FormattedText
            Available shortcuts and the range of selectable items.
        """
        keys = "Y/N" if self.inline else f"1-{min(len(self.choices), 9)}"
        arrows = "←→" if self.inline else "↑↓"
        if self.asciiOnly():
            arrows = "Arrows"
        if self.columns() < 52:
            keys = f"{arrows} {keys}   Enter   Ctrl+C"
            return FormattedText([(_NUMBER, fill(keys, self.columns()))])
        return FormattedText(
            [
                (_NUMBER, f"  {arrows}  {keys}"),
                (_HINT, " choose   "),
                (_NUMBER, "Enter"),
                (_HINT, " accept   "),
                (_NUMBER, "Ctrl+C"),
                (_HINT, " cancel"),
            ]
        )

    def cursor(self) -> Point:
        """
        Keep keyboard focus on the active choice when the menu scrolls.

        Returns
        -------
        Point
            Logical menu position associated with the current selection.
        """
        return Point(x=2, y=0 if self.inline else self.selected)

    def layout(self) -> Layout:
        """
        Assemble the question, choices, contextual help and navigation hint.

        Returns
        -------
        Layout
            Prompt-toolkit layout with keyboard focus on the selector.
        """
        control = FormattedTextControl(
            self.render, focusable=True, get_cursor_position=self.cursor, show_cursor=False
        )
        windows = [
            Window(FormattedTextControl(self.title), wrap_lines=True, dont_extend_height=True),
            Window(control, wrap_lines=True, dont_extend_height=True),
        ]
        if self.descriptions or self.label == MESSAGES["frontend"]:
            windows.append(
                Window(FormattedTextControl(self.detail), wrap_lines=True, dont_extend_height=True)
            )
        windows.append(
            Window(FormattedTextControl(self.navigation), wrap_lines=True, dont_extend_height=True)
        )
        return Layout(HSplit(windows), focused_element=control)
