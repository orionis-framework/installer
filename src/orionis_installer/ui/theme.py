"""
Share terminal styles and strip control sequences from external text.
"""

import re
from rich.theme import Theme

# Share the Reactor palette between Rich and the interactive prompt renderer.
CYAN = "#60e1ff"
BLUE = "#78aaff"
GOLD = "#ffce64"
INK = "#dceafb"
MUTED = "#97aec9"
EDGE = "#476886"
SELECT = "#123854"
PRIMARY = "#081523"
_BOLD_CYAN = f"bold {CYAN}"

THEME = Theme(
    {
        "orionis": _BOLD_CYAN,
        "logo_outline": f"bold {BLUE}",
        "logo_star": f"bold {GOLD}",
        "logo_spark": _BOLD_CYAN,
        "accent": CYAN,
        "blue": BLUE,
        "active": f"bold {PRIMARY} on {CYAN}",
        "success": "#62e4b5",
        "warning": GOLD,
        "error": "bold #ff867c",
        "muted": MUTED,
        "border": EDGE,
        "heading": f"bold {INK}",
        "number": _BOLD_CYAN,
        "command": INK,
    }
)

_ANSI = re.compile(r"\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)|\[[0-?]*[ -/]*[@-~]|[@-_])")


def terminal_text(value: object) -> str:
    """
    Remove terminal control sequences from an external value.

    Parameters
    ----------
    value : object
        Value to convert to text before removing ANSI, OSC, and control characters.

    Returns
    -------
    str
        Printable text that cannot issue terminal control commands.
    """
    text = _ANSI.sub("", str(value))
    return "".join(
        character for character in text if ord(character) >= 32 and not 127 <= ord(character) < 160
    )
