"""
Run authorized Git setup and schema migrations after project creation.
"""

import ast
import os
from collections.abc import Callable
from pathlib import Path
from typing import Protocol
from orionis_installer.configuration import (
    literal_value,
    read_env,
    set_env_value,
    set_literal_env,
    valid_sqlite_path,
)
from orionis_installer.exceptions import Cancelled, CompatibilityError, InstallerError
from orionis_installer.installer import project_python
from orionis_installer.messages import MESSAGES
from orionis_installer.models import (
    Database,
    InstallationResult,
    PostInstallOptions,
    Stack,
    State,
)
from orionis_installer.prerequisites import Prerequisites
from orionis_installer.processes import Runner
from orionis_installer.validation import is_redirect, validate_text


class PostUI(Protocol):
    """
    Define the interaction required by optional post-install operations.
    """

    def confirm(self, label: str, default: bool) -> bool:
        """
        Request an explicit answer to a post-install confirmation.

        Parameters
        ----------
        label : str
            Confirmation question displayed to the user.
        default : bool
            Answer selected when the user accepts the default.

        Returns
        -------
        bool
            Whether the user accepts the requested operation.
        """
        ...

    def text(
        self,
        label: str,
        default: str = "",
        *,
        validator: Callable[[str], object] | None = None,
        password: bool = False,
    ) -> str:
        """
        Request connection text with optional validation and password masking.

        Parameters
        ----------
        label : str
            Connection field label displayed to the user.
        default : str, optional
            Suggested value for a non-secret field.
        validator : Callable[[str], object] or None, optional
            Validation callback applied to the supplied text.
        password : bool, optional
            Whether to mask the user's input.

        Returns
        -------
        str
            Submitted connection field value.
        """
        ...

    def message(self, value: str, /) -> None:
        """
        Display a post-install progress or connection message.

        Parameters
        ----------
        value : str
            Non-secret message to display.

        Returns
        -------
        None
            Display the diagnostic through the active terminal interface.
        """
        ...

    def warning(self, value: str, /) -> None:
        """
        Display a post-install diagnostic without stopping independent work.

        Parameters
        ----------
        value : str
            Warning explaining a failed or deferred operation.

        Returns
        -------
        None
            Display a recoverable problem without interrupting other setup steps.
        """
        ...


def _seeder_files(root: Path) -> list[Path]:
    """
    Collect Python seeders without following filesystem redirects.

    Parameters
    ----------
    root : Path
        Root of the newly installed project.

    Returns
    -------
    list[Path]
        Python files under the project seeder directory.

    Raises
    ------
    CompatibilityError
        If the seeder directory or a descendant redirects to another path.
    """
    seeders = root / "database" / "seeders"
    paths: list[Path] = []
    if not seeders.exists():
        return paths
    if is_redirect(seeders):
        raise CompatibilityError(MESSAGES["seeders_directory_redirect"])
    for current, directories, filenames in os.walk(seeders, followlinks=False):
        for name in (*directories, *filenames):
            path = Path(current) / name
            if is_redirect(path):
                raise CompatibilityError(MESSAGES["seeders_tree_redirect"])
            if path.is_file() and path.suffix == ".py":
                paths.append(path)
    return paths


def seeder_safety(root: Path) -> None:
    """
    Inspect a seeder tree independently of schema migration execution.

    A generic AST pass cannot certify arbitrary executable code. This is a conservative
    guard that permits only empty modules, docstrings, and pass statements. Other
    seeder contracts require manual review before the user executes them separately.

    Parameters
    ----------
    root : Path
        Application directory whose seeder tree must be inspected recursively.

    Returns
    -------
    None
        Confirm that the seeder tree can be inspected safely.

    Raises
    ------
    CompatibilityError
        If the seeder tree redirects paths, contains invalid syntax, or executes code.
    """
    paths = _seeder_files(root)
    for path in paths:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError, UnicodeError:
            raise CompatibilityError(MESSAGES["seeders_unreadable"]) from None
        # Only empty/docstring/pass modules have a provably inert contract. An absence
        # of literal password dict keys does not prove a dynamic seeder safe.
        inert = all(
            isinstance(node, ast.Pass)
            or (
                isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            )
            for node in tree.body
        )
        if not inert:
            raise CompatibilityError(MESSAGES["seeders_unsafe"])


def connection_values(root: Path) -> dict[str, str]:
    """
    Read verified connection keys without importing application configuration.

    Parameters
    ----------
    root : Path
        Application directory containing its local environment file.

    Returns
    -------
    dict[str, str]
        Decoded connection settings, with empty strings for missing keys.
    """
    values = read_env(root / ".env")
    return {
        key: literal_value(values.get(key))
        for key in (
            "DB_CONNECTION",
            "DB_HOST",
            "DB_PORT",
            "DB_DATABASE",
            "DB_USERNAME",
            "DB_PASSWORD",
            "DB_SERVICE_NAME",
            "DB_SID",
            "DB_DSN",
            "DB_TNS",
        )
    }


def valid_port(value: str) -> bool:
    """
    Check a bounded ASCII decimal port without unsafe integer conversion.

    Parameters
    ----------
    value : str
        Proposed database port text.

    Returns
    -------
    bool
        Whether the text represents a port between one and 65535.
    """
    return (
        1 <= len(value) <= 5 and value.isascii() and value.isdecimal() and 1 <= int(value) <= 65535
    )


def connection_ready(values: dict[str, str]) -> bool:
    """
    Check whether local or external connection settings are ready to use.

    Parameters
    ----------
    values : dict[str, str]
        Decoded connection keys returned by connection_values.

    Returns
    -------
    bool
        Whether SQLite names a persistent local file or external credentials are complete.
    """
    if values["DB_CONNECTION"] == Database.SQLITE.value:
        return valid_sqlite_path(values["DB_DATABASE"])
    target_key = "DB_SERVICE_NAME" if values["DB_CONNECTION"] == Database.ORACLE else "DB_DATABASE"
    return (
        all(
            values.get(key)
            for key in ("DB_HOST", "DB_PORT", target_key, "DB_USERNAME", "DB_PASSWORD")
        )
        and (target_key != "DB_SERVICE_NAME" or values[target_key] != "configure-me")
        and values["DB_USERNAME"] != "configure-me"
        and valid_port(values["DB_PORT"])
    )


def _connection_prompt(root: Path, ui: PostUI) -> bool:
    """
    Collect explicitly authorized connection fields into the local environment.

    Parameters
    ----------
    root : Path
        Application directory whose environment receives the connection settings.
    ui : PostUI
        Interface providing confirmation and protected password input.

    Returns
    -------
    bool
        Whether the user chose to configure and supplied all requested fields.

    Raises
    ------
    CompatibilityError
        If a required field is empty or the supplied port is invalid.
    """
    if not ui.confirm(MESSAGES["connection_configuration_prompt"], False):
        return False
    # Verified shared keys for the inspected drivers; .env never enters our environment.
    database_key = (
        "DB_SERVICE_NAME"
        if connection_values(root)["DB_CONNECTION"] == Database.ORACLE.value
        else "DB_DATABASE"
    )
    for key, label in (
        ("DB_HOST", MESSAGES["connection_host_label"]),
        ("DB_PORT", MESSAGES["connection_port_label"]),
        (
            database_key,
            MESSAGES["connection_oracle_service_label"]
            if database_key == "DB_SERVICE_NAME"
            else MESSAGES["connection_database_label"],
        ),
        ("DB_USERNAME", MESSAGES["connection_username_label"]),
        ("DB_PASSWORD", MESSAGES["connection_password_label"]),
    ):
        value = ui.text(label, password=key == "DB_PASSWORD")
        validate_text(value, label)
        if not value:
            raise CompatibilityError(MESSAGES["connection_incomplete"])
        if key == "DB_PORT":
            if not valid_port(value):
                raise CompatibilityError(MESSAGES["connection_port_invalid"])
            set_env_value(root / ".env", key, value, quote_mode="never")
        else:
            set_literal_env(root / ".env", key, value)
    return True


def _safe_connection_label(value: str) -> str:
    """
    Hide connection labels that could contain credentials or terminal controls.

    Parameters
    ----------
    value : str
        Database, service, or host value proposed for display.

    Returns
    -------
    str
        Original label when displayable, or the configured hidden-value message.
    """
    # Connection display is deliberately narrower than valid credential syntax.
    if any(c in value for c in "@\x1b\r\n") or "://" in value:
        return MESSAGES["connection_display_hidden"]
    return value


def migration_commands(result: InstallationResult) -> tuple[str, ...]:
    """
    Select application and framework migrations required by the installed stack.

    Parameters
    ----------
    result : InstallationResult
        Published application whose environment selects its service backends.

    Returns
    -------
    tuple[str, ...]
        Ordered Reactor commands, excluding application seeders.
    """
    commands: list[str] = []
    if (
        result.plan.stack != Stack.SLIM_REALTIME
        or (result.plan.path / "database" / "migrations").is_dir()
    ):
        commands.append("migrate")
    if result.plan.stack in {Stack.MASTER, Stack.SSR, Stack.INERTIA}:
        commands.append("auth:migrate")
    values = read_env(result.plan.path / ".env")
    values.setdefault("QUEUE_CONNECTION", result.queue_connection)
    for key, command in (
        ("CACHE_STORE", "cache:migrate"),
        ("QUEUE_CONNECTION", "queue:migrate"),
        ("TASKS_STORE", "schedule:migrate"),
        ("SESSION_DRIVER", "session:migrate"),
    ):
        if literal_value(values.get(key, "")) == "database":
            commands.append(command)
    return tuple(commands)


def _migrate(result: InstallationResult, runner: Runner, ui: PostUI, no_interaction: bool) -> State:
    """
    Apply schema migrations with the verified application's own interpreter.

    Reactor only runs seeders when its separate ``--seed`` option is supplied.
    Schema migrations therefore do not require inspecting or executing seeders.

    Parameters
    ----------
    result : InstallationResult
        Published application and selected database connection.
    runner : Runner
        Process runner executing the application's own interpreter.
    ui : PostUI
        Interface displaying the connection and obtaining pending credentials.
    no_interaction : bool
        Whether missing credentials must fail without prompting.

    Returns
    -------
    State
        Completed migrations, or skipped when none apply or connection setup is declined.

    Raises
    ------
    CompatibilityError
        If the effective connection is changed or incomplete, or Python is unavailable.
    InstallerError
        If the application's migration command fails.
    """
    root = result.plan.path
    commands = migration_commands(result)
    if not commands:
        return State.SKIPPED
    values = connection_values(root)
    if values["DB_CONNECTION"] != result.plan.activeDatabase.value:
        raise CompatibilityError(MESSAGES["connection_changed"])
    if not connection_ready(values):
        if values["DB_CONNECTION"] == Database.SQLITE.value:
            raise CompatibilityError(MESSAGES["sqlite_path_invalid"])
        if no_interaction:
            raise CompatibilityError(MESSAGES["non_interactive_connection_incomplete"])
        if not _connection_prompt(root, ui):
            return State.SKIPPED
        values = connection_values(root)
        if not connection_ready(values):
            raise CompatibilityError(MESSAGES["connection_invalid"])
    database_name = (
        values["DB_SERVICE_NAME"]
        if values["DB_CONNECTION"] == Database.ORACLE.value
        else values["DB_DATABASE"]
    )
    label = MESSAGES["connection_display"].format(
        connection=values["DB_CONNECTION"], database=_safe_connection_label(database_name)
    )
    if values["DB_CONNECTION"] != Database.SQLITE.value:
        label += MESSAGES["connection_display_host"].format(
            host=_safe_connection_label(values["DB_HOST"])
        )
    ui.message(label + MESSAGES["migration_data_warning"])
    # Exact equivalent of `uv run --no-sync python -B reactor migrate`,
    # without further syncing or selecting an interpreter from uvx/PATH.
    python = project_python(root)
    for command in commands:
        ui.message(MESSAGES["migration_command"].format(command=command))
        runner.run([python, "-B", "reactor", command], cwd=root, timeout=300)
    return State.COMPLETED


def _setup_warning(attribute: str, exc: InstallerError | OSError) -> str:
    """
    Explain a failed setup step without exposing raw operating system diagnostics.

    Parameters
    ----------
    attribute : str
        Result field for the failing operation.
    exc : InstallerError or OSError
        Error reported by the optional setup step.

    Returns
    -------
    str
        Safe warning including any risk of partially applied migrations.
    """
    message = str(exc) if isinstance(exc, InstallerError) else MESSAGES["post_files_failed"]
    if attribute == "migrations" and not isinstance(exc, CompatibilityError):
        message += MESSAGES["migration_partial_warning"]
    return message


def run_post_install(
    result: InstallationResult,
    options: PostInstallOptions,
    prerequisites: Prerequisites,
    runner: Runner,
    ui: PostUI,
    *,
    no_interaction: bool,
) -> None:
    """
    Execute authorized follow-up operations and record their independent outcomes.

    Parameters
    ----------
    result : InstallationResult
        Published application's mutable operation states and warning collection.
    options : PostInstallOptions
        Explicit choices or unset values governed by interaction policy.
    prerequisites : Prerequisites
        Verified Git executable used for repository initialization.
    runner : Runner
        Process runner for Git and Reactor.
    ui : PostUI
        Interface for confirmations, connection input, and diagnostics.
    no_interaction : bool
        Whether unset choices are skipped without prompting.

    Returns
    -------
    None
        Record each requested operation and any warnings on the supplied result.

    Raises
    ------
    Cancelled
        If the user interrupts a prompt or an operation.
    """
    for attribute, flag, question, default in (
        ("git", options.git, MESSAGES["post_git_prompt"], True),
        (
            "migrations",
            options.migrate,
            MESSAGES["post_migration_prompt"],
            False,
        ),
    ):
        try:
            selected = flag
            if selected is None:
                selected = not no_interaction and ui.confirm(question, default)
            if not selected:
                setattr(result, attribute, State.SKIPPED)
                continue
            setattr(result, attribute, State.RUNNING)
            if attribute == "git":
                runner.run([prerequisites.git, "init"], cwd=result.plan.path, timeout=30)
            elif attribute == "migrations":
                setattr(result, attribute, _migrate(result, runner, ui, no_interaction))
                continue
            setattr(result, attribute, State.COMPLETED)
        except KeyboardInterrupt, Cancelled:
            setattr(result, attribute, State.CANCELLED)
            raise Cancelled(MESSAGES["post_cancelled"].format(path=result.plan.path)) from None
        except (InstallerError, OSError) as exc:
            setattr(result, attribute, State.FAILED)
            message = _setup_warning(attribute, exc)
            result.warnings.append(message)
            ui.warning(message)
