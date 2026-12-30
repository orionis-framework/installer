"""
Draw the installer as a single grid of terminal cells, independent of the event loop.
"""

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
ACCENT = "bold " + CYAN
TITLE = "bold " + INK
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

    @property
    def value(self) -> str:
        """
        Read a machine choice or the live text buffer.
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
    """
    return sum(get_cwidth(text) for _, text in line)


def _clip(text: str, width: int) -> str:
    """
    Shorten a single fragment without splitting double-width characters.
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
    """
    if _width(right) + 3 >= width:
        return _fit(left, width)
    return _fit(left, width - _width(right)) + right


def _wrap(text: str, width: int, style: str = MUTED) -> list[Line]:
    """
    Wrap labels and long paths, keeping every path character available for review.
    """
    width = max(2, width)
    lines: list[Line] = []
    for paragraph in text.splitlines() or [""]:
        clean = terminal_text(paragraph)
        start = 0
        while start < len(clean):
            end = start
            cells = 0
            while end < len(clean):
                cells += get_cwidth(clean[end])
                if cells > width:
                    break
                end += 1
            if end < len(clean):
                gap = clean.rfind(" ", start + 1, end)
                if gap - start > width // 2:
                    end = gap + 1
            end = max(start + 1, end)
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


def _header(width: int, tall: bool, branded: bool) -> list[Line]:
    """
    Give the wordmark and runtime a stable location as the window resizes.
    """
    version = f"v{__version__}"
    if tall:
        details = [
            [(TITLE, "Application installer")],
            [(GOLD, version), (EDGE, "   /   "), (MUTED, "Python 3.14")],
            [(GREEN, "● "), (INK, f"{len(SKELETONS)} official templates")],
        ]
        lines: list[Line] = []
        for i, icon in enumerate(_LOGO if branded else [[], [], []]):
            row = i - 2 if branded else i
            line = [("", "  "), *icon]
            if 0 <= row < len(_WORDMARK):
                line.append(
                    (
                        ACCENT if row < 2 else "bold " + BLUE,
                        ("   " if branded else "") + _WORDMARK[row],
                    )
                )
                line = _between(line, details[row] + [("", "  ")], width)
            lines.append(line)
        return lines
    left = [(ACCENT, " ORIONIS "), (TITLE, "Installer "), (GOLD, version)]
    right = [(MUTED, "Python 3.14   "), (GREEN, "● "), (INK, f"{len(SKELETONS)} templates ")]
    return [_between(left, right if width >= 58 else [], width)]


def _rail(step: int, width: int) -> Line:
    """
    Show the current step, completed steps and remaining work.
    """
    if width < 65:
        return [
            (ACTION, f" {step + 1} / 5 "),
            (TITLE, "  " + STEPS[step]),
            (EDGE, "  ──  "),
            (MUTED, STEPS[step + 1] if step + 1 < len(STEPS) else "Orionis"),
        ]
    blocks = [
        [
            (
                ACTION if i == step else GREEN if i < step else MUTED,
                f" {'✓' if i < step else f'{i + 1:02}'} {label} ",
            )
        ]
        for i, label in enumerate(STEPS)
    ]
    gap = max(1, (width - sum(map(_width, blocks))) // 4)
    parts: Line = []
    for i, block in enumerate(blocks):
        if i:
            separator = "─" * gap if gap < 3 else " " + "─" * (gap - 2) + " "
            parts.append((GREEN if i <= step else EDGE, separator))
        parts.extend(block)
    return parts


def _catalog(q: Question, width: int, room: int) -> list[Line]:
    """
    Scroll the active row into view; use a second line for branch names when tall.
    """
    rows: list[Line] = []
    n = len(q.choices)
    stride = 3 if room >= n * 3 + 1 else 2 if room >= n * 2 + 1 else 1
    slots = min(n, room // stride)
    start = max(0, min(q.selected - slots // 2, n - slots))
    if room > slots * stride and room >= 8:
        rows.append([])
    for i in range(start, start + slots):
        value, label = q.choices[i]
        active = i == q.selected
        marker = "❯" if active else " "
        main = [
            (ACCENT if active else EDGE, f" {marker} {i + 1:02}  "),
            (TITLE if active else INK, label),
        ]
        note = ""
        if q.key == "stack":
            note = STACKS[Stack(value)].branch if value != "inertia" else "Vue / React / Svelte"
        elif q.key == "frontend":
            note = INERTIA_SOURCES[Frontend(value)].branch
        if stride == 1 and note and width >= _width(main) + len(note) + 3:
            main = _between(main, [(CYAN if active else MUTED, note + " ")], width)
        rows.append(_fit(main, width, FOCUS if active else ""))
        if stride > 1:
            rows.append(
                _fit(
                    [(CYAN if active else MUTED, "       " + note)], width, FOCUS if active else ""
                )
                if note
                else []
            )
            if stride == 3:
                rows.append([])
    return rows


def _branch(key: str, value: str) -> Line:
    """
    Identify the selected branch even when the catalog cannot fit a second column.
    """
    if value == "inertia":
        return [(CYAN, "Choose a frontend next")]
    src = STACKS[Stack(value)] if key == "stack" else INERTIA_SOURCES[Frontend(value)]
    return [(MUTED, "Branch  "), (CYAN, src.branch)]


def _about(q: Question, width: int, room: int) -> list[Line]:
    """
    Preview what the selected template or driver includes before confirmation.
    """
    value, caption = q.choices[q.selected]
    source = q.key in ("stack", "frontend")
    features: tuple[str, ...] = ()
    if q.key == "stack":
        stack = Stack(value)
        description = STACKS[stack].description
        features = _FEATURES[value]
    elif q.key == "frontend":
        description = _CLIENTS[value]
        features = (
            "TypeScript and Vite",
            "resources/js/app.tsx" if value == "react" else "resources/js/app.ts",
            "Browser and SSR builds",
        )
    else:
        description = _SERVICES[q.key][value]
        if value in ("sqlite", "local"):
            features = ("Local configuration", "No external credentials")
        elif value == "all":
            choices = STORAGE_CHOICES if q.key == "storage" else DATABASE_CHOICES
            features = tuple(label for key, label in choices if key not in ("all", "local"))
        else:
            features = ("Credentials in .env", "Keep secrets outside Git")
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


def _overview(s: Screen, width: int) -> list[Line]:
    """
    Review the real destination, branch and requested drivers, wrapping every value.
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
                ("Storage", dict(STORAGE_CHOICES)[plan.active_storage.value]),
                ("Database", dict(DATABASE_CHOICES)[plan.active_database.value]),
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
        if value:
            if label in ("Author", "Email") and get_cwidth(value) + 8 <= width:
                lines.append([(MUTED, label.ljust(8)), (INK, value)])
            else:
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


def _form(s: Screen, q: Question, width: int, room: int) -> list[Line]:
    """
    Keep previously entered project fields visible alongside the active control.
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
        selected = key == q.key
        lines.append([(ACCENT if selected else MUTED, MESSAGES[key])])
        if selected:
            lines.append(_editor(q, width))
        else:
            lines.append([(INK if s.values.get(key) else EDGE, "   " + (s.values.get(key) or "—"))])
        if room >= 12:
            lines.append([])
    if room >= 14:
        lines.insert(0, [])
    return lines


def _options(q: Question, width: int) -> Line:
    """
    Render an unambiguous choice, with keyboard focus independent of color.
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
    """
    s.limit = max(0, len(items) - room)
    s.offset = min(s.limit, max(s.offset, 0))
    return items[s.offset : s.offset + room]


def _progress(s: Screen, width: int, room: int) -> list[Line]:
    """
    Report real phase transitions, never estimate download percentage.
    """
    elapsed = max(0, int(monotonic() - s.started)) if s.started else 0
    if s.result:
        result = s.result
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
        icon, style = (
            ("✓", GREEN) if i < s.stage else (spinner, ACCENT) if i == s.stage else ("○", MUTED)
        )
        if room >= 9 or i == s.stage:
            lines.append([(style, f"  {icon}  "), (TITLE if i == s.stage else style, label)])
            if room >= 19:
                lines.append([])
    if s.status:
        lines.extend([[], *_wrap(s.status, width)])
    return lines


def _panels(s: Screen, width: int, height: int) -> list[Line]:
    """
    Stack details under the active question or dock a persistent side panel.
    """
    q = s.question
    if q and q.key == "stack" and q.value == "inertia" and (client := s.values.get("frontend")):
        # An explicit --frontend already determines the only compatible template.
        q = Question("frontend", q.label, [(client, f"Inertia / {client.title()}")], 0)
    split = width >= 76 and height >= 12
    main = round((width - 1) * 0.55) if split else width
    side = width - main - 1
    inner, room = main - 4, height - 2
    title = "Installation result" if s.result else "Creating your application"
    detail = ""
    side_title = "Your project"
    right: list[Line] = []
    s.limit = 0
    if q and (q.key in _SERVICES or q.key in ("stack", "frontend")):
        title = _CAPTIONS[q.key]
        detail = f"{q.selected + 1} / {len(q.choices)}"
        if split:
            left = _catalog(q, inner, room)
            side_title = "Selection details"
            right = _about(q, side - 4, room)
        else:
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
    elif q and q.key in (*_FIELDS, "input"):
        title = _CAPTIONS.get(q.key, "Project details")
        if q.key in _FIELDS:
            detail = f"{_FIELDS.index(q.key) + 1} / 4"
        left = _form(s, q, inner, room)
    elif q:
        title = _CAPTIONS[q.key]
        question = _wrap(q.label, inner, TITLE)
        items = _overview(s, inner) if q.key == "review" else _wrap(s.status, inner)
        if q.key == "review":
            metadata = _metadata(s, side - 4 if split else inner)
            if split:
                side_title = "Project settings"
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
    else:
        left = _progress(s, inner, room)
    if s.limit:
        detail = f"Scroll {s.offset + 1}/{s.limit + 1}"
    a = _frame(title, detail, left, main, height, active=True)
    if not split:
        return a
    if not right:
        right = _overview(s, side - 4)
        if len(right) + 1 < room:
            right.insert(0, [])
    b = _frame(side_title, "", right, side, height)
    return [line + [("", " ")] + other for line, other in zip(a, b, strict=True)]


def _footer(s: Screen, width: int) -> Line:
    """
    Show only available actions, prioritizing confirmation and cancellation.
    """
    q = s.question
    hints = []
    if s.result:
        hints = [("Enter", "Finish")]
    elif q:
        if q.key in {"setup", "review"}:
            hints = [("← →", "Choose"), ("Enter", "Confirm")]
        elif q.choices:
            hints = [("Enter", "Continue")]
            if len(q.choices) > 1:
                hints.insert(0, ("↑ ↓", "Move"))
                hints.append((f"1–{len(q.choices)}", "Select"))
        else:
            hints = [("Enter", "Continue"), ("Ctrl+U", "Clear")]
    if s.back and q:
        hints.insert(2, ("Esc", "Back"))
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


def render(screen: Screen, columns: int, rows: int, *, ascii_only: bool = False) -> Line:
    """
    Produce an exact-height viewport and reserve the last terminal column.
    """
    width = max(1, columns - 1)
    if width < 36 or rows < 12:
        lines: list[Line] = [
            [(ACCENT, " ORIONIS")],
            [(INK, " Enlarge to 37 × 12")],
            [(GOLD, " Ctrl+C to exit")],
        ]
    else:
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
        if errors:
            lines.extend(errors)
        elif screen.limit:
            lines.append([(GOLD, " PgUp / PgDn  "), (INK, "Scroll for details")])
        else:
            q = screen.question
            if q and q.fresh:
                lines.append([(MUTED, " Type to replace  ·  Enter to keep")])
            elif q and q.key in ("author_name", "author_email") and not q.text:
                lines.append([(MUTED, " Press Enter to skip this field.")])
            else:
                lines.append([])
        lines.append(_fit(_footer(screen, width), width, PANEL))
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
