"""
Enforce the framework's Python naming and NumPy documentation conventions.
"""

import ast
import re
from pathlib import Path

import pytest

from orionis_installer.models import InstallationPlan, InstallationResult
from orionis_installer.ui.output import Output
from orionis_installer.ui.prompts import Prompts

_ROOT = Path(__file__).resolve().parents[1]
_FILES = sorted(
    path
    for folder in ("src/orionis_installer", "tests", "scripts")
    for path in (_ROOT / folder).rglob("*.py")
)
_METHOD = re.compile(r"_{0,2}[a-z][a-zA-Z0-9]*")
_FUNCTION = re.compile(r"_{0,2}[a-z][a-z0-9_]*")
_CLASS = re.compile(r"_?[A-Z][a-zA-Z0-9]*")
_SECTION = re.compile(r"^([A-Za-z ]+)\n-+\n", re.MULTILINE)
_HOOKS = {"enter_alternate_screen", "quit_alternate_screen"}


def _signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    """
    Read all explicit parameters in declaration order, including variadic arguments.

    Parameters
    ----------
    node : ast.FunctionDef or ast.AsyncFunctionDef
        Declaration being compared with its documentation.

    Returns
    -------
    list[str]
        Parameter names without an implicit instance or class reference.
    """
    args = node.args
    order = (*args.posonlyargs, *args.args, args.vararg, *args.kwonlyargs, args.kwarg)
    names = [arg.arg for arg in order if arg is not None]
    return names[1:] if names and names[0] in ("self", "cls") else names


def _check_documentation(node: ast.FunctionDef | ast.AsyncFunctionDef, doc: str) -> None:
    """
    Check parameter order, section contents and return or generator documentation.

    Parameters
    ----------
    node : ast.FunctionDef or ast.AsyncFunctionDef
        Function, method or local callback defined in this repository.
    doc : str
        Dedented text from the declaration.

    Returns
    -------
    None
        Report missing or mismatched documentation at the declaration.
    """
    blocks = _SECTION.split(doc)
    sections = dict(zip(blocks[1::2], blocks[2::2], strict=True))
    assert sections.keys() & {"Returns", "Yields"}, node.name
    assert "Examples" not in sections, node.name
    documented = []
    for section, body in sections.items():
        if section not in {"Parameters", "Returns", "Yields", "Raises"}:
            continue
        for entry in re.split(r"\n(?=\S)", body.strip()):
            header, _, description = entry.partition("\n")
            assert description.startswith("    "), (node.name, header)
            assert description.strip(), (node.name, header)
            if section == "Parameters":
                names, _, annotation = header.partition(" : ")
                assert annotation.strip(), (node.name, header)
                documented.extend(name.strip(" *") for name in names.split(","))
    assert documented == _signature(node), node.name


def _check_name(node: ast.FunctionDef | ast.AsyncFunctionDef, owner: ast.ClassDef | None) -> None:
    """
    Preserve Python protocol names and the two hooks inherited from DummyOutput.

    Parameters
    ----------
    node : ast.FunctionDef or ast.AsyncFunctionDef
        Declaration whose name is checked.
    owner : ast.ClassDef or None
        Direct parent for a method, or None for a standalone or nested function.

    Returns
    -------
    None
        Require camelCase for methods and snake_case for other functions.
    """
    if owner is None:
        assert _FUNCTION.fullmatch(node.name), node.name
        return
    if node.name.startswith("__") and node.name.endswith("__"):
        return
    if node.name in _HOOKS and any(ast.unparse(base) == "DummyOutput" for base in owner.bases):
        return
    assert _METHOD.fullmatch(node.name), node.name


@pytest.mark.parametrize("path", _FILES, ids=lambda path: path.relative_to(_ROOT).as_posix())
def test_framework_conventions(path: Path) -> None:
    """
    Check the installer, verification scripts and tests with the same naming policy.

    Parameters
    ----------
    path : Path
        Python source file selected from the repository inventory.

    Returns
    -------
    None
        Identify the declaration that violates the naming or documentation rules.
    """
    source = path.read_text(encoding="utf-8-sig")
    lines = source.splitlines()
    tree = ast.parse(source, filename=str(path))
    owners = {
        method: cls
        for cls in ast.walk(tree)
        if isinstance(cls, ast.ClassDef)
        for method in cls.body
    }
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        doc = ast.get_docstring(node)
        assert doc, getattr(node, "name", path)
        assert lines[node.body[0].lineno - 1].strip() in {'"""', 'r"""'}, node.body[0].lineno
        if isinstance(node, ast.ClassDef):
            assert _CLASS.fullmatch(node.name), node.name
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _check_name(node, owners.get(node))
            _check_documentation(node, doc)


def test_legacy_property_access(tmp_path: Path) -> None:
    """
    Retain the read-only attributes published in 1.3 alongside the camelCase names.

    Parameters
    ----------
    tmp_path : Path
        Unused destination for a project plan that never performs installation.

    Returns
    -------
    None
        Confirm that the legacy and current names refer to the same properties.
    """
    plan = InstallationPlan("site", tmp_path / "site")
    result = InstallationResult(plan)
    output = Output(no_color=True, width=80)
    prompts = Prompts(no_color=True)
    assert plan.active_storage is plan.activeStorage
    assert plan.active_database is plan.activeDatabase
    assert result.exit_code == result.exitCode
    assert output.panel_width == output.panelWidth
    assert output.line_character == output.lineCharacter
    assert prompts.color_depth == prompts.colorDepth
