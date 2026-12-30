import os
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
    fragments: list[tuple[str, str]] = []
    marker = ">" if ascii_only else "❯"
    default_marker = MESSAGES["default_marker"] if width >= 26 else " *"
    compact = width < 32
    prefix_width = 3 if compact else 7  # Marker, shortcut and spacing.
    column = (
        prefix_width
        + 4
        + max(
            get_cwidth(terminal_text(caption)) + (len(default_marker) if value == default else 0)
            for value, caption in choices
        )
    )
    show_branches = bool(branches) and width >= column + max(
        get_cwidth(terminal_text(branch)) for branch in (branches or {}).values()
    )
    for index, (value, caption) in enumerate(choices):
        active = index == selected
        if index:
            fragments.append(("", "  " if inline else "\n"))
        if inline:
            fragments.append(
                (
                    "class:primary" if active else "class:hint",
                    f" [{terminal_text(caption)}] " if active else f"  {terminal_text(caption)}  ",
                )
            )
            if value == default:
                fragments.append(("class:default", default_marker))
            continue
        focus = " class:selected" if active else ""
        text = terminal_text(caption)
        prefix = marker if active else " "
        fragments.append(("class:marker" + focus, prefix if compact else f" {prefix} "))
        number = f"{index + 1} " if compact else f"{index + 1:02d}  "
        fragments.append(("class:number" + focus, number))
        fragments.append(("class:description" + focus, text))
        used = prefix_width + get_cwidth(text)
        if value == default:
            fragments.append(("class:default" + focus, default_marker))
            used += len(default_marker)
        if show_branches and branches:
            branch = terminal_text(branches.get(value, ""))
            fragments.append(("class:branch" + focus, " " * (column - used) + branch))
            used = column + get_cwidth(branch)
        if active:
            fragments.append(("class:selected", " " * max(0, width - used)))
    return FormattedText(fragments)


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
        """
        self.callback = callback

    def validate(self, document: Document) -> None:
        """
        Validate input and position any failure at the end of the text.

        Parameters
        ----------
        document : Document
            Current prompt-toolkit input buffer.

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
        """
        self.no_color = no_color or "NO_COLOR" in os.environ

    @property
    def color_depth(self) -> ColorDepth:
        """
        Choose the terminal color depth for the configured preference.

        Returns
        -------
        ColorDepth
            Monochrome depth without color, or the extended ANSI palette depth.
        """
        return ColorDepth.DEPTH_1_BIT if self.no_color else ColorDepth.DEPTH_8_BIT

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
        session: PromptSession[str] = PromptSession(
            style=PROMPT_STYLE, color_depth=self.color_depth
        )
        return session.prompt(
            FormattedText(
                [
                    ("class:question", "  " + terminal_text(label) + "\n"),
                    (
                        "class:hint",
                        "  " + MESSAGES["password_hint" if password else "text_hint"] + "\n",
                    ),
                    ("class:marker", "  > "),
                ]
            ),
            default=terminal_text(default),
            validator=InputValidator(validator) if validator else None,
            validate_while_typing=True,
            is_password=password,
        )

    def select(  # NOSONAR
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
        selected = values.index(default)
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
            """
            nonlocal selected
            selected = 0 if event.key_sequence[0].key == "home" else len(values) - 1
            event.app.invalidate()

        if not inline:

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
                """
                nonlocal selected
                candidate = int(event.data) - 1
                if candidate < len(values):
                    selected = candidate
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
            """
            nonlocal selected
            selected = (selected - 1) % len(values)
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
            """
            nonlocal selected
            selected = (selected + 1) % len(values)
            event.app.invalidate()

        @bindings.add("enter")
        def accept(event: KeyPressEvent) -> None:
            """
            Finish the selector with the currently selected machine value.

            Parameters
            ----------
            event : KeyPressEvent
                Enter key event providing the selector application.
            """
            event.app.exit(result=values[selected])

        if inline and values == ["yes", "no"]:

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
                """
                nonlocal selected
                selected = 0 if event.data.lower() == "y" else 1
                event.app.invalidate()

        @bindings.add("c-c")
        def cancel(event: KeyPressEvent) -> None:
            """
            Finish the selector with a user cancellation exception.

            Parameters
            ----------
            event : KeyPressEvent
                Ctrl+C event providing the selector application.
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
            """
            event.app.exit(exception=EOFError())

        def columns() -> int:
            """
            Reserve one terminal cell to avoid automatic line wrapping on resize.
            """
            return max(1, min(104, get_app().output.get_size().columns - 1))

        def ascii_only() -> bool:
            """
            Keep interactive markers portable on legacy terminals.
            """
            return not (get_app().output.encoding() or "").lower().startswith("utf")

        def title() -> FormattedText:
            """
            Show the active position alongside the selection question when space permits.
            """
            question = terminal_text(label)
            index = "" if inline else f"  {selected + 1} / {len(values)}"
            space = columns() - get_cwidth(question + index) - 4
            if space < 3:
                return FormattedText([("class:question", fill(question, columns()))])
            rule = "-" if ascii_only() else "─"
            return FormattedText(
                [
                    ("class:edge", rule * 2 + " "),
                    ("class:question", question),
                    ("class:edge", " " + rule * space),
                    ("class:marker", index),
                ]
            )

        def render() -> FormattedText:
            """
            Render current selection markers and the visible default caption.

            Returns
            -------
            FormattedText
                Styled choice lines for the current selection state.
            """
            return selector_text(
                choices,
                selected,
                default,
                inline=inline,
                width=columns(),
                ascii_only=ascii_only(),
                branches=branches,
            )

        def detail() -> FormattedText:
            """
            Display guidance for the currently active option.

            Returns
            -------
            FormattedText
                Sanitized contextual text with space above the navigation hint.
            """
            assert descriptions is not None
            explanation = terminal_text(descriptions.get(values[selected], ""))
            if label == MESSAGES["frontend"]:
                value = values[selected]
                if columns() >= 48:
                    entry = "app.tsx" if value == "react" else "app.ts"
                    explanation = f"TypeScript  /  resources/js/{entry}"
                else:
                    explanation = "TypeScript  /  " + branches.get(value, "")
            return FormattedText(
                [
                    (
                        "class:hint",
                        fill(
                            explanation,
                            max(3, columns()),
                            initial_indent="  ",
                            subsequent_indent="  ",
                        ),
                    )
                ]
            )

        def navigation() -> FormattedText:
            """
            Reflect the actual keyboard range and keep consent separate from navigation.
            """
            keys = "Y/N" if inline else f"1-{min(len(choices), 9)}"
            arrows = "Arrows" if ascii_only() else ("←→" if inline else "↑↓")
            if columns() < 52:
                keys = f"{arrows} {keys}   Enter   Ctrl+C"
                return FormattedText([("class:number", fill(keys, columns()))])
            return FormattedText(
                [
                    ("class:number", f"  {arrows}  {keys}"),
                    ("class:hint", " choose   "),
                    ("class:number", "Enter"),
                    ("class:hint", " accept   "),
                    ("class:number", "Ctrl+C"),
                    ("class:hint", " cancel"),
                ]
            )

        def cursor() -> Point:
            """
            Keep keyboard focus on the active choice when the menu scrolls.

            Returns
            -------
            Point
                Logical menu position associated with the current selection.
            """
            return Point(x=2, y=0 if inline else selected)

        control = FormattedTextControl(
            render, focusable=True, get_cursor_position=cursor, show_cursor=False
        )

        layout = Layout(
            HSplit(
                [
                    Window(FormattedTextControl(title), wrap_lines=True, dont_extend_height=True),
                    Window(control, wrap_lines=True, dont_extend_height=True),
                    *(
                        [
                            Window(
                                FormattedTextControl(detail),
                                wrap_lines=True,
                                dont_extend_height=True,
                            )
                        ]
                        if descriptions or label == MESSAGES["frontend"]
                        else []
                    ),
                    Window(
                        FormattedTextControl(navigation), wrap_lines=True, dont_extend_height=True
                    ),
                ]
            ),
            focused_element=control,
        )
        application: Application[str] = Application(
            layout=layout,
            key_bindings=bindings,
            style=PROMPT_STYLE,
            color_depth=self.color_depth,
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
