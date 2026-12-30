"""
Exercise responsive layouts, keyboard editing and approval controls.
"""

from pathlib import Path
import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.utils import get_cwidth
from orionis_installer.models import Frontend, InstallationPlan, Stack
from orionis_installer.ui.messages import MESSAGES, STORAGE_CHOICES
from orionis_installer.ui.screen import Question, Screen, _wrap, render
from orionis_installer.ui.wizard import Wizard, _choose, _edit


def _paint(s: Screen, w: int, h: int, ascii_only: bool = False) -> str:
    """
    Assert that a complete frame uses one fewer column than its viewport.

    Parameters
    ----------
    s : Screen
        Wizard state for the current frame.
    w : int
        Available terminal columns.
    h : int
        Available terminal rows.
    ascii_only : bool, optional
        Whether the renderer must use ASCII characters only.

    Returns
    -------
    str
        Rendered rows joined by newlines, with styling removed.

    Raises
    ------
    AssertionError
        If frame dimensions, encoding or control characters violate the contract.
    """
    text = "".join(value for _, value in render(s, w, h, ascii_only=ascii_only))
    rows = text.split("\n")
    assert len(rows) == h
    assert all(get_cwidth(line) == w - 1 for line in rows)
    assert not ascii_only or text.isascii()
    assert "\x1b" not in text
    assert "\r" not in text
    return text


@pytest.mark.parametrize("ascii_only", [False, True])
@pytest.mark.parametrize(
    "w,h",
    [
        (8, 2),
        (20, 8),
        (37, 12),
        (45, 15),
        (76, 24),
        (77, 24),
        (80, 24),
        (89, 32),
        (110, 32),
        (160, 46),
    ],
)
def test_adaptive_layout(w: int, h: int, ascii_only: bool, tmp_path: Path) -> None:
    """
    Keep the selected option and confirmation visible at every supported size.

    Parameters
    ----------
    w : int
        Available terminal columns.
    h : int
        Available terminal rows.
    ascii_only : bool, optional
        Whether the terminal requires the ASCII fallback.
    tmp_path : Path
        Parent of the proposed application directory.

    Returns
    -------
    None
        Check the active selection, review controls and installation frames.
    """
    active = w >= 37 and h >= 12
    s = Screen()
    for i in range(8):
        assert s.question is not None
        s.question.selected = i
        frame = _paint(s, w, h, ascii_only)
        if active:
            assert f"{i + 1:02}  {s.question.choices[i][1]}" in frame
            assert "Enter" in frame
    s.question = Question("storage", MESSAGES["storage"], STORAGE_CHOICES, 2)
    _paint(s, w, h, ascii_only)
    s.question = Question("name", "Name", [], 0, "café 東京", 4)
    s.error = "\x1b[32mInvalid\x1b[0m"
    _paint(s, w, h, ascii_only)
    s.error = ""
    s.plan = InstallationPlan(
        "demo",
        tmp_path / "demo",
        stack=Stack.INERTIA,
        frontend=Frontend.REACT,
        description="東京" * 750,
    )
    s.question = Question("review", MESSAGES["confirm"], [("yes", "Yes"), ("no", "No")], 1)
    s.back = True
    text = _paint(s, w, h, ascii_only)
    if active:
        assert "Cancel" in text
        assert "Enter" in text
        assert "Esc" in text
        assert "PgUp" in text
        s.offset = s.limit
        assert "Cancel" in _paint(s, w, h, ascii_only)
    s.question = None
    s.status = "Connecting…"
    for stage in range(6):
        s.stage = stage
        _paint(s, w, h, ascii_only)


def test_resize_preserves_inertia_and_review(tmp_path: Path) -> None:
    """
    Preserve the chosen adapter and review details across terminal resizes.

    Parameters
    ----------
    tmp_path : Path
        Parent of the proposed Svelte project directory.

    Returns
    -------
    None
        Check the selected branch and reset the scroll offset when the review fits.
    """
    q = Question(
        "frontend", MESSAGES["frontend"], [(x.value, x.value.title()) for x in Frontend], 2
    )
    s = Screen(q, back=True)
    for width, height in [(110, 32), (37, 12), (80, 24)]:
        assert "inertia_svelte_1.x" in _paint(s, width, height)
        assert q.value == "svelte"
    s.plan = InstallationPlan(
        "site", tmp_path / "site", stack=Stack.INERTIA, frontend=Frontend.SVELTE
    )
    s.question = Question("review", MESSAGES["confirm"], [("yes", "Yes"), ("no", "No")], 0)
    s.values = {"git": "True", "migrate": "False"}
    _paint(s, 37, 12)
    s.offset = s.limit
    assert s.offset
    text = _paint(s, 130, 38)
    assert s.offset == s.limit == 0
    assert "inertia_svelte_1.x" in text
    assert "Git         Yes" in text
    assert "Migrations  No" in text


def test_private_input_and_control_sequences() -> None:
    """
    Keep plaintext and control sequences out of password frames.

    Returns
    -------
    None
        Check the Unicode and ASCII password masks and strip terminal commands.
    """
    q = Question("input", "Password", [], 0, "secret-password", 5, password=True)
    s = Screen(q, error="bad\x1b]0;title\x07")
    for w in (37, 80, 140):
        frame = _paint(s, w, 24)
        assert "secret" not in frame
        assert "title" not in frame
        assert "•" in frame
        assert "*" in _paint(s, w, 24, True)


def test_monochrome_caret_and_selection() -> None:
    """
    Make the current text selection and cursor visible without relying on color.

    Returns
    -------
    None
        Verify reverse video for both the selected suggestion and the active character.
    """
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        wizard = Wizard({}, no_color=True)
        q = Question("name", "Name", [], 0, "demo", 4, fresh=True)
        wizard.screen.question = q
        assert ("bold reverse", "demo") in wizard._draw()
        _edit(q, "left", "")
        assert ("bold reverse", "o") in wizard._draw()


def test_text_editing_and_navigation() -> None:
    """
    Edit suggestions, paste a single line and navigate without implicit approval.

    Returns
    -------
    None
        Check the edited buffer, cursor position and highlighted menu entry.
    """
    q = Question("name", "Name", [], 0, "demo", 4, fresh=True)
    _edit(q, "text", "a")
    _edit(q, "<bracketed-paste>", "bc café")
    _edit(q, "c-w", "")
    assert q.text == "abc "
    _edit(q, "c-h", "")
    _edit(q, "home", "")
    _edit(q, "delete", "")
    assert q.text == "bc"
    _edit(q, "right", "")
    _edit(q, "c-u", "")
    assert q.text == "c"
    assert q.cursor == 0
    _edit(q, "end", "")
    _edit(q, "c-a", "")
    _edit(q, "c-k", "")
    assert not q.text
    menu = Question()
    _choose(menu, "home", "")
    _choose(menu, "up", "")
    assert menu.value == "inertia"
    _choose(menu, "down", "")
    assert menu.selected == 0
    _choose(menu, "text", "8")
    assert menu.value == "inertia"
    _choose(menu, "<bracketed-paste>", "1")
    assert menu.value == "inertia"


def test_review_wrap_preserves_all_characters() -> None:
    """
    Preserve spaces, accented characters and wide glyphs in long values.

    Returns
    -------
    None
        Compare reconstructed text and cell widths across several line lengths.
    """
    value = "C:/workspace/東京/my app/path with spaces/Zürich/" * 12
    for width in (5, 17, 31):
        rows = _wrap(value, width)
        assert "".join(text for row in rows for _, text in row) == value
        assert all(sum(get_cwidth(text) for _, text in row) <= width for row in rows)


def test_explicit_adapter_displays_its_real_branch() -> None:
    """
    Show the branch chosen through the explicit frontend option.

    Returns
    -------
    None
        Check the selected branch and the absence of an unnecessary frontend prompt.
    """
    q = Question(choices=[("inertia", "Inertia")], selected=0)
    s = Screen(q, values={"frontend": "svelte"})
    for w, h in [(37, 12), (80, 24), (110, 32)]:
        frame = _paint(s, w, h)
        assert "inertia_svelte_1.x" in frame
        assert "Choose a frontend next" not in frame
