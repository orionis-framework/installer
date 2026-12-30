"""
Draw the installer as a single grid of terminal cells, independent of the event loop.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from time import monotonic
from prompt_toolkit.utils import get_cwidth
from orionis_installer import __version__
from orionis_installer.models import (
    DEFAULT_STACK,
    INERTIA_SOURCES,
    SKELETONS,
    STACKS,
    Frontend,
    InstallationPlan,
    InstallationResult,
    Stack,
)
from orionis_installer.ui.messages import (
    DATABASE_CHOICES,
    DATABASE_DESCRIPTIONS,
    MESSAGES,
    STACK_CHOICES,
    STORAGE_CHOICES,
    STORAGE_DESCRIPTIONS,
)
from orionis_installer.ui.output import _WORDMARK, _logo_rows, next_steps, quote_directory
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

type Line = list[tuple[str, str]]
type Choices = list[tuple[str, str]]
BASE = f"bg:{PRIMARY}"
PANEL = "bg:#0e2033"
FOCUS = f"bg:{SELECT}"
ACTION = f"bold {PRIMARY} bg:{CYAN}"
GREEN = "#62e4b5"
RED = "#ff958b"
ACCENT = f"bold {CYAN}"
TITLE = f"bold {INK}"
_BRAND = {"logo_outline": BLUE, "logo_star": GOLD, "logo_spark": CYAN, "": ""}
_LOGO = [[(_BRAND[style], cell) for cell, style in row] for row in _logo_rows(compact=True)]
STEPS = ("Template", "Project", "Services", "Review", "Install")
PHASES = (
    "Check requirements",
    "Download template",
    "Configure project",
    "Install dependencies",
    "Verify application",
    "Project setup",
)
_FIELDS = ("name", "description", "author_name", "author_email")
_CAPTIONS = {
    "stack": "Application stack",
    "frontend": "Inertia frontend",
    "storage": "File storage",
    "database": "Database",
    "default_storage": "Default disk",
    "default_database": "Default connection",
    "review": "Installation plan",
    "setup": "Project setup",
    "input": "Connection settings",
}
_SERVICES = {
    "storage": STORAGE_DESCRIPTIONS,
    "default_storage": STORAGE_DESCRIPTIONS,
    "database": DATABASE_DESCRIPTIONS,
    "default_database": DATABASE_DESCRIPTIONS,
}
_FEATURES = {
    "master": ("Accounts and permissions", "HTTP, MCP and WebSockets", "Console commands"),
    "blank": (
        "Minimal project layout",
        "Routing and configuration",
        "Ready for custom modules",
    ),
    "ssr": ("HTML views and layouts", "Session authentication", "User administration"),
    "slim_api": ("JSON endpoints", "Interactive API docs", "OpenAPI schema"),
    "slim_mcp": ("MCP tools", "HTTP and stdio transports", "Explicit browser origins"),
    "slim_worker": ("Database queue", "Background jobs", "Task scheduler"),
    "slim_realtime": ("WebSocket routes", "Realtime connections", "Health endpoint"),
    "inertia": ("Vue, React or Svelte", "TypeScript and Vite", "Session authentication"),
}
_CLIENTS = {
    "vue": "Vue 3 with single-file components and TypeScript.",
    "react": "React with TypeScript and TSX pages.",
    "svelte": "Svelte components with TypeScript.",
}
_ASCII = str.maketrans(
    {
        "╭": "+",
        "╮": "+",
        "╰": "+",
        "╯": "+",
        "─": "-",
        "│": "|",
        "↑": "^",
        "↓": "v",
        "←": "<",
        "→": ">",
        "❯": ">",
        "✓": "+",
        "●": "*",
        "◆": "*",
        "·": ".",
        "…": "~",
        "•": "*",
        "▸": ">",
        "○": "o",
        "✦": "*",
        "▌": "|",
        "┄": "-",
        "━": "=",
        "›": ">",
        "✔": "+",
        "–": "-",
        "—": "-",
        "×": "x",
        "◐": "|",
        "◓": "/",
        "◑": "-",
        "◒": "\\",
    }
)


@dataclass
class Question:
    """
    Store the active control. Only editable text fields use text and cursor.
    """

    key: str = "stack"
    label: str = MESSAGES["stack"]
    choices: Choices = field(default_factory=lambda: list(STACK_CHOICES))
    selected: int = field(default_factory=lambda: list(STACKS).index(DEFAULT_STACK))
    text: str = ""
    cursor: int = 0
    password: bool = False
    fresh: bool = False
    descriptions: Mapping[str, str] | None = None

    @property
    def value(self) -> str:
        """
        Read a machine choice or the live text buffer.

        Returns
        -------
        str
            Selected machine value or current field text.
        """
        return self.choices[self.selected][0] if self.choices else self.text


@dataclass
class Screen:
    """
    Retain only public project fields, never connection details or credentials.
    """

    question: Question | None = field(default_factory=Question)
    values: dict[str, str] = field(default_factory=dict)
    plan: InstallationPlan | None = None
    result: InstallationResult | None = None
    instructions: list[tuple[str, str]] | None = None
    back: bool = False
    error: str = ""
    status: str = ""
    stage: int = -1
    started: float = 0
    stopping: bool = False
    offset: int = 0
    limit: int = 0

    @property
    def step(self) -> int:
        """
        Locate the focused group in the progress rail.

        Returns
        -------
        int
            Index of the active group in the five-step progress indicator.
        """
        key = self.question.key if self.question else ""
        if key in ("stack", "frontend"):
            return 0
        if key in _FIELDS:
            return 1
        if key in _SERVICES:
            return 2
        return 3 if key == "review" else 4


def _width(line: Line) -> int:
    """
    Count terminal cells, including wide characters.

    Parameters
    ----------
    line : Line
        Ordered style and text fragments in the input row.

    Returns
    -------
    int
        Number of visible cells needed to display the complete row.
    """
    return sum(get_cwidth(text) for _, text in line)


def _clip(text: str, width: int) -> str:
    """
    Shorten a single fragment without splitting double-width characters.

    Parameters
    ----------
    text : str
        Text to measure and display in terminal cells.
    width : int
        Available width in terminal cells.

    Returns
    -------
    str
        Original text if it fits, or an abbreviated fragment ending in an ellipsis.
    """
    if width <= 0:
        return ""
    if get_cwidth(text) <= width:
        return text
    used = 0
    for i, char in enumerate(text):
        used += get_cwidth(char)
        if used >= width:
            return text[:i] + "…"
    return text


def _fit(line: Line, width: int, fill: str = "") -> Line:
    """
    Clip and pad a row, applying a common background to its fragments.

    Parameters
    ----------
    line : Line
        Ordered style and text fragments in the input row.
    width : int
        Available width in terminal cells.
    fill : str
        Background style for padding and unstyled fragments.

    Returns
    -------
    Line
        Fragments clipped and padded to exactly the requested cell count.
    """
    out: Line = []
    for style, text in line:
        if width <= 0:
            break
        clean = terminal_text(text)
        part = _clip(clean, width)
        if part:
            out.append((style if "bg:" in style else (fill + " " + style).strip(), part))
        width -= get_cwidth(part)
        if part != clean:
            break
    if width > 0:
        out.append((fill, " " * width))
    return out


def _between(left: Line, right: Line, width: int) -> Line:
    """
    Dock the right group at the edge when there is room.

    Parameters
    ----------
    left : Line
        Leading content that takes priority when space is limited.
    right : Line
        Trailing content to align with the final column.
    width : int
        Available width in terminal cells.

    Returns
    -------
    Line
        Combined row, with trailing content omitted if it cannot fit.
    """
    if _width(right) + 3 >= width:
        return _fit(left, width)
    return _fit(left, width - _width(right)) + right


def _wrap_end(text: str, start: int, width: int) -> int:
    """
    Choose a cell-aware line break, preferring a nearby space.

    Parameters
    ----------
    text : str
        Single line of sanitized input.
    start : int
        Index of the first character to include.
    width : int
        Available width in terminal cells.

    Returns
    -------
    int
        Exclusive end position, always advancing by at least one character.
    """
    end = start
    cells = 0
    while end < len(text):
        cells += get_cwidth(text[end])
        if cells > width:
            break
        end += 1
    if end < len(text):
        gap = text.rfind(" ", start + 1, end)
        if gap - start > width // 2:
            end = gap + 1
    return max(start + 1, end)


def _wrap(text: str, width: int, style: str = MUTED) -> list[Line]:
    """
    Wrap labels and long paths, keeping every path character available for review.

    Parameters
    ----------
    text : str
        Text to measure and display in terminal cells.
    width : int
        Available width in terminal cells.
    style : str
        Text style applied to each wrapped fragment.

    Returns
    -------
    list[Line]
        Display rows that preserve every printable character in the supplied value.
    """
    width = max(2, width)
    lines: list[Line] = []
    for paragraph in text.splitlines() or [""]:
        clean = terminal_text(paragraph)
        start = 0
        while start < len(clean):
            end = _wrap_end(clean, start, width)
            lines.append([(style, clean[start:end])])
            start = end
        if not clean:
            lines.append([])
    return lines


def _frame(
    title: str, detail: str, lines: list[Line], width: int, height: int, *, active: bool = False
) -> list[Line]:
    """
    Draw an inset panel with an optional right-aligned counter.

    Parameters
    ----------
    title : str
        Heading embedded in the upper border.
    detail : str
        Optional counter or prompt context.
    lines : list[Line]
        Content rows inside the panel border.
    width : int
        Available width in terminal cells.
    height : int
        Available rows including both borders.
    active : bool
        Highlight the panel that has keyboard focus.

    Returns
    -------
    list[Line]
        Panel rows including the heading, body and bottom border.
    """
    edge = CYAN if active else EDGE
    title = " " + _clip(title, width - 7) + " "
    right = " " + detail + " " if detail and len(detail) + get_cwidth(title) + 8 <= width else ""
    top = [
        (edge, "╭─"),
        (ACCENT if active else TITLE, title),
        (edge, "─" * (width - 5 - get_cwidth(title) - get_cwidth(right))),
        (MUTED, right),
        (edge, "──╮"),
    ]
    body = [top]
    for i in range(height - 2):
        row = lines[i] if i < len(lines) else []
        body.append(
            [(edge, "│"), (PANEL, " ")] + _fit(row, width - 4, PANEL) + [(PANEL, " "), (edge, "│")]
        )
    body.append([(edge, "╰" + "─" * (width - 2) + "╯")])
    return body


def _wordmark(width: int, branded: bool, version: str) -> list[Line]:
    """
    Place the installer wordmark beside the runtime and template count.

    Parameters
    ----------
    width : int
        Available width in terminal cells.
    branded : bool
        Whether there is room for the full logo.
    version : str
        Version string displayed by the installer.

    Returns
    -------
    list[Line]
        Header rows with the optional logo aligned next to the lettering.
    """
    details = [
        [(TITLE, "Application installer")],
        [(GOLD, version), (EDGE, "   /   "), (MUTED, "Python 3.14")],
        [(GREEN, "● "), (INK, f"{len(SKELETONS)} official templates")],
    ]
    lines: list[Line] = []
    indent = "   " if branded else ""
    styles = (ACCENT, ACCENT, f"bold {BLUE}")
    for i, icon in enumerate(_LOGO if branded else [[], [], []]):
        row = i - 2 if branded else i
        line = [("", "  "), *icon]
        if 0 <= row < len(_WORDMARK):
            line.append(
                (
                    styles[row],
                    indent + _WORDMARK[row],
                )
            )
            line = _between(line, details[row] + [("", "  ")], width)
        lines.append(line)
    return lines


def _header(width: int, tall: bool, branded: bool) -> list[Line]:
    """
    Give the wordmark and runtime a stable location as the window resizes.

    Parameters
    ----------
    width : int
        Available width in terminal cells.
    tall : bool
        Reserve three rows for the full wordmark.
    branded : bool
        Include the larger logo alongside the wordmark.

    Returns
    -------
    list[Line]
        Branding and runtime information sized for the current viewport.
    """
    version = f"v{__version__}"
    if tall:
        return _wordmark(width, branded, version)
    left = [(ACCENT, " ORIONIS "), (TITLE, "Installer "), (GOLD, version)]
    right = [(MUTED, "Python 3.14   "), (GREEN, "● "), (INK, f"{len(SKELETONS)} templates ")]
    return [_between(left, right if width >= 58 else [], width)]


def _step_label(index: int, label: str, step: int) -> Line:
    """
    Mark one step as complete, active or upcoming.

    Parameters
    ----------
    index : int
        Zero-based position of the item within the list.
    label : str
        Display caption for the current option.
    step : int
        Index of the active step in the progress rail.

    Returns
    -------
    Line
        Styled progress label, including a check mark or sequence number.
    """
    if index < step:
        return [(GREEN, f" ✓ {label} ")]
    return [(ACTION if index == step else MUTED, f" {index + 1:02} {label} ")]


def _rail(step: int, width: int) -> Line:
    """
    Show the current step, completed steps and remaining work.

    Parameters
    ----------
    step : int
        Zero-based index of the current installation step.
    width : int
        Available width in terminal cells.

    Returns
    -------
    Line
        Step labels and indicators for completed and pending sections.
    """
    if width < 65:
        return [
            (ACTION, f" {step + 1} / 5 "),
            (TITLE, "  " + STEPS[step]),
            (EDGE, "  ──  "),
            (MUTED, STEPS[step + 1] if step + 1 < len(STEPS) else "Orionis"),
        ]
    blocks = [_step_label(i, label, step) for i, label in enumerate(STEPS)]
    gap = max(1, (width - sum(map(_width, blocks))) // 4)
    parts: Line = []
    for i, block in enumerate(blocks):
        if i:
            separator = "─" * gap if gap < 3 else " " + "─" * (gap - 2) + " "
            parts.append((GREEN if i <= step else EDGE, separator))
        parts.extend(block)
    return parts


def _catalog_note(key: str, value: str) -> str:
    """
    Identify the branch or frontend choices for a template row.

    Parameters
    ----------
    key : str
        Question key indicating the selector type.
    value : str
        Machine identifier of the selected option.

    Returns
    -------
    str
        Catalog note, or an empty string for a service selector.
    """
    if key == "frontend":
        return INERTIA_SOURCES[Frontend(value)].branch
    if key != "stack":
        return ""
    if value == "inertia":
        return "Vue / React / Svelte"
    return STACKS[Stack(value)].branch


def _catalog_item(q: Question, index: int, width: int, stride: int) -> list[Line]:
    """
    Draw a single option and its branch at the selected row density.

    Parameters
    ----------
    q : Question
        Current question with its editable buffer or highlighted option.
    index : int
        Zero-based position of the item within the list.
    width : int
        Available width in terminal cells.
    stride : int
        Number of rows allocated to each visible option.

    Returns
    -------
    list[Line]
        One to three rows, with a common background for the focused item.
    """
    value, label = q.choices[index]
    active = index == q.selected
    marker = "❯" if active else " "
    fill = FOCUS if active else ""
    note_style = CYAN if active else MUTED
    main = [
        (ACCENT if active else EDGE, f" {marker} {index + 1:02}  "),
        (TITLE if active else INK, label),
    ]
    note = _catalog_note(q.key, value)
    if stride == 1 and note and width >= _width(main) + len(note) + 3:
        main = _between(main, [(note_style, note + " ")], width)
    rows = [_fit(main, width, fill)]
    if stride > 1:
        rows.append(_fit([(note_style, "       " + note)], width, fill) if note else [])
    if stride == 3:
        rows.append([])
    return rows


def _catalog(q: Question, width: int, room: int) -> list[Line]:
    """
    Scroll the active row into view; use a second line for branch names when tall.

    Parameters
    ----------
    q : Question
        Current question, including its selection or editable buffer.
    width : int
        Available width in terminal cells.
    room : int
        Available content rows after reserving the border and controls.

    Returns
    -------
    list[Line]
        Visible choices with the active item kept inside the viewport.
    """
    rows: list[Line] = []
    n = len(q.choices)
    stride = min(3, max(1, (room - 1) // n))
    slots = min(n, room // stride)
    start = max(0, min(q.selected - slots // 2, n - slots))
    if room > slots * stride and room >= 8:
        rows.append([])
    for i in range(start, start + slots):
        rows.extend(_catalog_item(q, i, width, stride))
    return rows


def _branch(key: str, value: str) -> Line:
    """
    Identify the selected branch even when the catalog cannot fit a second column.

    Parameters
    ----------
    key : str
        Selector that owns the highlighted option.
    value : str
        Machine identifier of the selected stack or frontend.

    Returns
    -------
    Line
        Branch label or a hint to select an Inertia frontend.
    """
    if value == "inertia":
        return [(CYAN, "Choose a frontend next")]
    src = STACKS[Stack(value)] if key == "stack" else INERTIA_SOURCES[Frontend(value)]
    return [(MUTED, "Branch  "), (CYAN, src.branch)]


def _preview(q: Question, value: str) -> tuple[str, tuple[str, ...]]:
    """
    Describe the selected template, frontend or service.

    Parameters
    ----------
    q : Question
        Current question with its editable buffer or highlighted option.
    value : str
        Machine identifier of the selected option.

    Returns
    -------
    tuple[str, tuple[str, ...]]
        Description and the feature names displayed with it.
    """
    if q.key == "stack":
        return STACKS[Stack(value)].description, _FEATURES[value]
    if q.key == "frontend":
        return _CLIENTS[value], (
            "TypeScript and Vite",
            "resources/js/app.tsx" if value == "react" else "resources/js/app.ts",
            "Browser and SSR builds",
        )
    description = _SERVICES[q.key][value]
    if value in ("sqlite", "local"):
        return description, ("Local configuration", "No external credentials")
    if value == "all":
        choices = STORAGE_CHOICES if q.key == "storage" else DATABASE_CHOICES
        return description, tuple(label for key, label in choices if key not in ("all", "local"))
    return description, ("Credentials in .env", "Keep secrets outside Git")


def _about(q: Question, width: int, room: int) -> list[Line]:
    """
    Preview what the selected template or driver includes before confirmation.

    Parameters
    ----------
    q : Question
        Current question, including its selection or editable buffer.
    width : int
        Available width in terminal cells.
    room : int
        Available content rows after reserving the border and controls.

    Returns
    -------
    list[Line]
        Description, branch and included features of the highlighted choice.
    """
    value, caption = q.choices[q.selected]
    source = q.key in ("stack", "frontend")
    description, features = _preview(q, value)
    if q.descriptions:
        description = q.descriptions.get(value, description)
    lines: list[Line] = [[(GOLD, "◆  "), (TITLE, caption)], [], *_wrap(description, width)]
    if source:
        lines.extend([[], _branch(q.key, value)])
    if room - len(lines) >= 4:
        lines.extend([[], [(BLUE, "INCLUDED" if source else "SETUP")]])
        for name in features:
            lines.extend(
                [
                    [(GREEN, "  ✓  " if i == 0 else "     "), *line]
                    for i, line in enumerate(_wrap(name, width - 5, INK))
                ]
            )
    if room - len(lines) >= 4 and source:
        lines.extend([[], [(BLUE, "REPOSITORY")], [(MUTED, "orionis-framework/skeleton")]])
    if room > len(lines):
        lines.insert(0, [])
    return lines


def _project_rows(s: Screen) -> list[tuple[str, str]]:
    """
    Collect public project fields from the current draft or the validated plan.

    Parameters
    ----------
    s : Screen
        Installer state for the current screen.

    Returns
    -------
    list[tuple[str, str]]
        Ordered label and value pairs for the project summary.
    """
    plan = s.plan
    data = s.values.copy()
    if s.question and s.question.key == "name" and not s.question.password:
        data["name"] = s.question.text
    rows: list[tuple[str, str]] = []
    if plan:
        rows = [
            ("Project", plan.name),
            ("Location", str(plan.path)),
            ("Template", plan.source.label),
        ]
        if plan.frontend:
            rows.append(("Frontend", plan.frontend.value.title()))
        rows.extend(
            [
                ("Branch", plan.source.branch),
                ("Storage", dict(STORAGE_CHOICES)[plan.activeStorage.value]),
                ("Database", dict(DATABASE_CHOICES)[plan.activeDatabase.value]),
                ("Extras", ", ".join(plan.extras) or "None"),
            ]
        )
    else:
        frontend = data.get("frontend") if data.get("stack") == "inertia" else None
        stack = Stack(data.get("stack") or DEFAULT_STACK)
        src = INERTIA_SOURCES[Frontend(frontend)] if frontend else STACKS[stack]
        rows = [
            ("Project", data.get("name", "orionis-app") or "—"),
            ("Template", src.label),
            ("Frontend", frontend.title() if frontend else ""),
            ("Branch", src.branch),
            ("Storage", dict(STORAGE_CHOICES).get(data.get("storage", ""), "Local")),
            ("Database", dict(DATABASE_CHOICES).get(data.get("database", ""), "SQLite")),
        ]
    return rows


def _overview(s: Screen, width: int) -> list[Line]:
    """
    Review the real destination, branch and requested drivers, wrapping every value.

    Parameters
    ----------
    s : Screen
        Current installer state, including the active question and project plan.
    width : int
        Available width in terminal cells.

    Returns
    -------
    list[Line]
        Project summary with long paths wrapped for review.
    """
    rows = _project_rows(s)
    lines: list[Line] = []
    label_width = 13 if width >= 35 else 10
    for key, value in rows:
        if not value:
            continue
        content_width = width - label_width
        if width < 30:
            lines.append([(MUTED, key)])
            lines.extend(_wrap(value, width, INK))
            continue
        for index, part in enumerate(_wrap(value, content_width, CYAN if key == "Branch" else INK)):
            lines.append([(MUTED, (key if not index else "").ljust(label_width)), *part])
    return lines


def _metadata(s: Screen, width: int) -> list[Line]:
    """
    Show the source, metadata and explicit post-install choices before approval.

    Parameters
    ----------
    s : Screen
        Current installer state, including the active question and project plan.
    width : int
        Available width in terminal cells.

    Returns
    -------
    list[Line]
        Project details and post-install decisions, empty until a plan is available.
    """
    plan = s.plan
    if not plan:
        return []
    lines: list[Line] = []
    for label, value in (
        ("Description", plan.description),
        ("Author", plan.author_name),
        ("Email", plan.author_email),
        ("Source", plan.source.repository),
    ):
        if not value:
            continue
        if label in ("Author", "Email") and get_cwidth(value) + 8 <= width:
            lines.append([(MUTED, label.ljust(8)), (INK, value)])
            continue
        if label == "Source" and lines and lines[-1]:
            lines.append([])
        lines.extend([[(MUTED, label)], *_wrap(value, width, INK), []])
    for label, key in (("Git", "git"), ("Migrations", "migrate")):
        choice = {"True": "Yes", "False": "No"}.get(s.values.get(key, ""), "Ask after install")
        lines.append([(MUTED, label.ljust(12)), (INK, choice)])
    if s.values.get("verbose"):
        lines.extend([[], *_wrap(MESSAGES["verbose_plan"], width)])
    return lines


def _editor(q: Question, width: int) -> Line:
    """
    Keep the caret in view and never expose a password, even in a clipped value.

    Parameters
    ----------
    q : Question
        Current question, including its selection or editable buffer.
    width : int
        Available width in terminal cells.

    Returns
    -------
    Line
        Styled field contents and caret, masking any private input.
    """
    text = "•" * len(q.text) if q.password else q.text
    if q.fresh:
        return _fit([(ACCENT, " ❯ "), (ACTION, text or " ")], width, FOCUS)
    start = q.cursor
    used = 0
    while start:
        used += get_cwidth(text[start - 1])
        if used > width - 6:
            break
        start -= 1
    before = text[start : q.cursor]
    caret = text[q.cursor : q.cursor + 1] or " "
    return _fit(
        [(ACCENT, " ❯ "), (INK, before), (ACTION, caret), (INK, text[q.cursor + 1 :])], width, FOCUS
    )


def _project_field(s: Screen, q: Question, key: str, width: int) -> list[Line]:
    """
    Display one project field with a focused editor or a saved value.

    Parameters
    ----------
    s : Screen
        Installer state for the current screen.
    q : Question
        Current question with its editable buffer or highlighted option.
    key : str
        Project field shown at this form position.
    width : int
        Available width in terminal cells.

    Returns
    -------
    list[Line]
        A field label followed by the active editor or a summary row.
    """
    if key == q.key:
        return [[(ACCENT, MESSAGES[key])], _editor(q, width)]
    saved = s.values.get(key)
    return [[(MUTED, MESSAGES[key])], [(INK if saved else EDGE, "   " + (saved or "—"))]]


def _form(s: Screen, q: Question, width: int, room: int) -> list[Line]:
    """
    Keep previously entered project fields visible alongside the active control.

    Parameters
    ----------
    s : Screen
        Current installer state, including the active question and project plan.
    q : Question
        Current question, including its selection or editable buffer.
    width : int
        Available width in terminal cells.
    room : int
        Available content rows after reserving the border and controls.

    Returns
    -------
    list[Line]
        Rows for the current field and any other visible project fields.
    """
    if q.key == "input":
        return [
            [],
            *_wrap(q.label, width, TITLE),
            [],
            _editor(q, width),
            [],
            [(MUTED, "Input hidden" if q.password else "Saved only in the project .env")],
        ]
    lines: list[Line] = []
    if room < 9:
        return [[(CYAN, q.label)], _editor(q, width)]
    for key in _FIELDS:
        lines.extend(_project_field(s, q, key, width))
        if room >= 12:
            lines.append([])
    if room >= 14:
        lines.insert(0, [])
    return lines


def _options(q: Question, width: int) -> Line:
    """
    Render an unambiguous choice, with keyboard focus independent of color.

    Parameters
    ----------
    q : Question
        Current question, including its selection or editable buffer.
    width : int
        Available width in terminal cells.

    Returns
    -------
    Line
        Confirmation buttons with a marker for the active choice.
    """
    choices = ("Create project", "Cancel") if q.key == "review" and width >= 32 else ("Yes", "No")
    row: Line = []
    for index, caption in enumerate(choices):
        active = index == q.selected
        row.append((ACTION if active else MUTED, (" ❯ " if active else "   ") + caption + " "))
        row.append(("", "  "))
    return row


def _scroll(s: Screen, items: list[Line], room: int) -> list[Line]:
    """
    Keep keyboard paging within the current layout, including after a resize.

    Parameters
    ----------
    s : Screen
        Current installer state, including the active question and project plan.
    items : list[Line]
        Rows to page through in their original order.
    room : int
        Available content rows after reserving the border and controls.

    Returns
    -------
    list[Line]
        Visible rows after clamping the stored offset to the available space.
    """
    s.limit = max(0, len(items) - room)
    s.offset = min(s.limit, max(s.offset, 0))
    return items[s.offset : s.offset + room]


def _result_rows(s: Screen, result: InstallationResult, width: int, room: int) -> list[Line]:
    """
    Display the verified runtime, setup results and next steps.

    Parameters
    ----------
    s : Screen
        Installer state for the current screen.
    result : InstallationResult
        Completed installation and follow-up outcomes.
    width : int
        Available width in terminal cells.
    room : int
        Number of available content rows.

    Returns
    -------
    list[Line]
        Visible portion of the installation result and its follow-up commands.
    """
    rows: list[Line] = [
        [
            (
                GOLD if result.warnings else GREEN,
                MESSAGES["ready_warnings" if result.warnings else "ready"],
            )
        ],
        [(MUTED, "Python       "), (INK, result.python_version or "—")],
        [(MUTED, "Framework    "), (INK, result.framework_version or "—")],
        [(MUTED, "Git          "), (INK, result.git.value)],
        [(MUTED, "Migrations   "), (INK, result.migrations.value)],
    ]
    for warning in result.warnings:
        rows.extend(_wrap(warning, width, GOLD))
    rows.extend([[], [(BLUE, "NEXT STEPS")]])
    rows.extend(_wrap("cd " + quote_directory(result.plan.path), width, CYAN))
    if s.instructions is None:
        s.instructions = next_steps(result)
    for kind, value in s.instructions:
        style = {"warning": GOLD, "hint": MUTED}.get(kind, CYAN)
        rows.extend(_wrap(value, width, style))
    return _scroll(s, rows, room)


def _phase_row(index: int, stage: int, label: str, spinner: str) -> Line:
    """
    Mark a completed, active or pending installation phase.

    Parameters
    ----------
    index : int
        Zero-based position of the item within the list.
    stage : int
        Index of the active installation phase.
    label : str
        Human-readable name of this phase.
    spinner : str
        Symbol for the current animation frame.

    Returns
    -------
    Line
        Phase marker followed by the phase label.
    """
    if index == stage:
        return [(ACCENT, f"  {spinner}  "), (TITLE, label)]
    icon, style = ("✓", GREEN) if index < stage else ("○", MUTED)
    return [(style, f"  {icon}  "), (style, label)]


def _progress(s: Screen, width: int, room: int) -> list[Line]:
    """
    Report real phase transitions, never estimate download percentage.

    Parameters
    ----------
    s : Screen
        Current installer state, including the active question and project plan.
    width : int
        Available width in terminal cells.
    room : int
        Available content rows after reserving the border and controls.

    Returns
    -------
    list[Line]
        Current installation stages or the completed result and next steps.
    """
    elapsed = max(0, int(monotonic() - s.started)) if s.started else 0
    if s.result:
        return _result_rows(s, s.result, width, room)
    spinner = "◐◓◑◒"[int(monotonic() * 7) % 4]
    lines: list[Line] = []
    if room > 10:
        lines.append(
            [
                (
                    GOLD if s.stopping else CYAN,
                    "  " + ("Stopping safely" if s.stopping else "Installing"),
                ),
                (MUTED, f"   {elapsed // 60:02}:{elapsed % 60:02}"),
            ]
        )
        lines.append([])
    for i, label in enumerate(PHASES):
        if room >= 9 or i == s.stage:
            lines.append(_phase_row(i, s.stage, label, spinner))
            if room >= 19:
                lines.append([])
    if s.status:
        lines.extend([[], *_wrap(s.status, width)])
    return lines


def _visible_question(s: Screen) -> Question | None:
    """
    Resolve a template preview when a frontend was supplied on the command line.

    Parameters
    ----------
    s : Screen
        Installer state for the current screen.

    Returns
    -------
    Question or None
        Question to show without modifying the editable state.
    """
    q = s.question
    if q and q.key == "stack" and q.value == "inertia" and (client := s.values.get("frontend")):
        # An explicit --frontend already determines the only compatible template.
        q = Question("frontend", q.label, [(client, f"Inertia / {client.title()}")], 0)
    return q


def _compact_catalog(q: Question, inner: int, room: int) -> list[Line]:
    """
    Keep the selected branch visible when the preview panel does not fit.

    Parameters
    ----------
    q : Question
        Current question with its editable buffer or highlighted option.
    inner : int
        Content width of the primary panel in terminal cells.
    room : int
        Number of available content rows.

    Returns
    -------
    list[Line]
        Catalog rows with a short preview underneath.
    """
    info = [line for line in _about(q, inner, room) if line]
    reserved = min(5, room - len(q.choices)) if room >= len(q.choices) + 3 else 1
    left = _catalog(q, inner, room - reserved)
    extra = info[1:]
    if q.key in ("stack", "frontend"):
        branch = _branch(q.key, q.value)
        extra = [branch, *(line for line in extra if line != branch)]
    if reserved >= 3:
        left.append([(EDGE, "─" * inner)])
        left.extend(extra[: reserved - 1])
    else:
        left.extend([[] for _ in range(room - 1 - len(left))])
        left.append(extra[0])
    return left


def _confirmation(
    s: Screen, q: Question, inner: int, room: int, side: int
) -> tuple[list[Line], list[Line]]:
    """
    Keep confirmation buttons visible while the plan and metadata scroll together.

    Parameters
    ----------
    s : Screen
        Installer state for the current screen.
    q : Question
        Current question with its editable buffer or highlighted option.
    inner : int
        Content width of the primary panel in terminal cells.
    room : int
        Number of available content rows.
    side : int
        Available width inside the optional details panel, or zero.

    Returns
    -------
    tuple[list[Line], list[Line]]
        Visible confirmation rows and optional metadata for the second panel.
    """
    right: list[Line] = []
    question = _wrap(q.label, inner, TITLE)
    items = _overview(s, inner) if q.key == "review" else _wrap(s.status, inner)
    if q.key == "review":
        metadata = _metadata(s, side or inner)
        if side:
            right = metadata
        else:
            items.extend([[], *metadata])
    available = max(0, room - len(question) - 2)
    s.limit = max(0, len(items) - available, len(right) - room)
    s.offset = min(s.limit, max(0, s.offset))
    start = min(s.offset, max(0, len(items) - available))
    left = items[start : start + available]
    left.extend([[] for _ in range(available - len(left))])
    left.extend([[], *question, _options(q, inner)])
    if len(right) > room:
        start = min(s.offset, len(right) - room)
        right = right[start : start + room]
    return left, right


def _panel_content(
    s: Screen, q: Question | None, inner: int, room: int, side: int
) -> tuple[str, str, list[Line], str, list[Line]]:
    """
    Choose the panel headings, counter and body for the active installation step.

    Parameters
    ----------
    s : Screen
        Installer state for the current screen.
    q : Question or None
        Question to display, or None during installation and on the result screen.
    inner : int
        Content width of the primary panel in terminal cells.
    room : int
        Number of available content rows.
    side : int
        Available width inside the optional details panel, or zero.

    Returns
    -------
    tuple[str, str, list[Line], str, list[Line]]
        Primary title, counter and rows followed by the secondary title and rows.
    """
    detail = ""
    side_title = "Your project"
    right: list[Line] = []
    s.limit = 0
    if q is None:
        title = "Installation result" if s.result else "Creating your application"
        left = _progress(s, inner, room)
    elif q.key in (*_SERVICES, "stack", "frontend"):
        title = _CAPTIONS[q.key]
        detail = f"{q.selected + 1} / {len(q.choices)}"
        if side:
            left = _catalog(q, inner, room)
            side_title = "Selection details"
            right = _about(q, side, room)
        else:
            left = _compact_catalog(q, inner, room)
    elif q.key in (*_FIELDS, "input"):
        title = _CAPTIONS.get(q.key, "Project details")
        if q.key in _FIELDS:
            detail = f"{_FIELDS.index(q.key) + 1} / 4"
        left = _form(s, q, inner, room)
    else:
        title = _CAPTIONS[q.key]
        left, right = _confirmation(s, q, inner, room, side)
        if q.key == "review":
            side_title = "Project settings"
    if s.limit:
        detail = f"Scroll {s.offset + 1}/{s.limit + 1}"
    return title, detail, left, side_title, right


def _panels(s: Screen, width: int, height: int) -> list[Line]:
    """
    Stack details under the active question or dock a persistent side panel.

    Parameters
    ----------
    s : Screen
        Current installer state, including the active question and project plan.
    width : int
        Available width in terminal cells.
    height : int
        Available rows including both borders.

    Returns
    -------
    list[Line]
        Single-column or two-column body for the available viewport.
    """
    q = _visible_question(s)
    split = width >= 76 and height >= 12
    main = round((width - 1) * 0.55) if split else width
    side = width - main - 1
    inner, room = main - 4, height - 2
    title, detail, left, side_title, right = _panel_content(
        s, q, inner, room, side - 4 if split else 0
    )
    a = _frame(title, detail, left, main, height, active=True)
    if not split:
        return a
    if not right:
        right = _overview(s, side - 4)
        if len(right) + 1 < room:
            right.insert(0, [])
    b = _frame(side_title, "", right, side, height)
    return [line + [("", " ")] + other for line, other in zip(a, b, strict=True)]


def _shortcuts(s: Screen) -> list[tuple[str, str]]:
    """
    List the keys available during the current step.

    Parameters
    ----------
    s : Screen
        Installer state for the current screen.

    Returns
    -------
    list[tuple[str, str]]
        Shortcut and caption pairs in order of importance.
    """
    q = s.question
    if s.result:
        return [("Enter", "Finish")]
    if not q:
        return []
    if q.key in {"setup", "review"}:
        hints = [("← →", "Choose"), ("Enter", "Confirm")]
    elif len(q.choices) > 1:
        hints = [("↑ ↓", "Move"), ("Enter", "Continue"), (f"1–{len(q.choices)}", "Select")]
    elif q.choices:
        hints = [("Enter", "Continue")]
    else:
        hints = [("Enter", "Continue"), ("Ctrl+U", "Clear")]
    if s.back:
        hints.insert(2, ("Esc", "Back"))
    return hints


def _footer(s: Screen, width: int) -> Line:
    """
    Show only available actions, prioritizing confirmation and cancellation.

    Parameters
    ----------
    s : Screen
        Current installer state, including the active question and project plan.
    width : int
        Available width in terminal cells.

    Returns
    -------
    Line
        Keyboard commands applicable to the current interaction.
    """
    q = s.question
    hints = _shortcuts(s)
    if width < 61 and q and not s.result:
        controls = "←→" if q.key in {"setup", "review"} else "↑↓"
        compact = [(ACCENT, f" {controls}  ")] if len(q.choices) > 1 else []
        compact.extend([(ACCENT, "Enter"), (INK, " OK ")])
        if s.back:
            compact.extend([(ACCENT, " Esc"), (INK, " Back")])
        return _between(compact, [(CYAN, "Ctrl+C"), (MUTED, " Exit ")], width)
    final = [(CYAN, "Ctrl+C"), (MUTED, " Cancel ")] if not s.result else []
    out: Line = []
    for key, label in hints:
        pair = [(ACCENT, " " + key), (INK, " " + label + "  ")]
        if _width(out + pair + final) > width and out:
            break
        out.extend(pair)
    return _between(out, final, width) if final else out


def _status_hint(screen: Screen) -> Line:
    """
    Choose the highest-priority navigation or editing hint.

    Parameters
    ----------
    screen : Screen
        Installer state for the current screen.

    Returns
    -------
    Line
        A single hint row, empty when there is no additional guidance.
    """
    if screen.limit:
        return [(GOLD, " PgUp / PgDn  "), (INK, "Scroll for details")]
    q = screen.question
    if q and q.fresh:
        return [(MUTED, " Type to replace  ·  Enter to keep")]
    if q and q.key in ("author_name", "author_email") and not q.text:
        return [(MUTED, " Press Enter to skip this field.")]
    return []


def _layout(screen: Screen, width: int, rows: int, ascii_only: bool) -> list[Line]:
    """
    Allocate rows to the header, progress rail, body, validation hints and shortcuts.

    Parameters
    ----------
    screen : Screen
        Installer state for the current screen.
    width : int
        Available width in terminal cells.
    rows : int
        Number of available terminal rows.
    ascii_only : bool
        Whether the terminal requires an ASCII fallback.

    Returns
    -------
    list[Line]
        Complete installer layout before cell padding and character conversion.
    """
    tall = width >= 76 and rows >= 24 and not ascii_only
    branded = tall and width >= 88 and rows >= 32
    lines = _header(width, tall, branded)
    if rows >= 28 and not branded:
        lines.append([])
    lines.append(_rail(screen.step, width))
    if rows >= 20:
        lines.append([])
    errors = _wrap(" ! " + terminal_text(screen.error), width, RED) if screen.error else []
    errors = errors[: min(3, rows - len(lines) - 9)]
    lines.extend(_panels(screen, width, rows - len(lines) - 1 - max(1, len(errors))))
    lines.extend(errors or [_status_hint(screen)])
    lines.append(_fit(_footer(screen, width), width, PANEL))
    return lines


def render(screen: Screen, columns: int, rows: int, *, ascii_only: bool = False) -> Line:
    """
    Produce an exact-height viewport and reserve the last terminal column.

    Parameters
    ----------
    screen : Screen
        Active question, plan, progress and scrolling state.
    columns : int
        Width of the terminal including its reserved last column.
    rows : int
        Height of the terminal in rows.
    ascii_only : bool
        Use portable characters for terminals without Unicode support.

    Returns
    -------
    Line
        Styled fragments separated by newlines for a single terminal frame.
    """
    width = max(1, columns - 1)
    if width < 36 or rows < 12:
        lines: list[Line] = [
            [(ACCENT, " ORIONIS")],
            [(INK, " Enlarge to 37 × 12")],
            [(GOLD, " Ctrl+C to exit")],
        ]
    else:
        lines = _layout(screen, width, rows, ascii_only)
    output: Line = []
    lines.extend([[] for _ in range(max(0, rows - len(lines)))])
    for i, row in enumerate(lines[:rows]):
        if i:
            output.append(("", "\n"))
        row = _fit(row, width, BASE)
        if ascii_only:
            row = [
                (style, part.translate(_ASCII).encode("ascii", "replace").decode())
                for style, part in row
            ]
            row = _fit(row, width, BASE)
        output.extend(row)
    return output
