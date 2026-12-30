"""
Verify environment generation against minimal skeleton contracts.
"""

import errno
import os
import time
from pathlib import Path
import pytest
from dotenv import dotenv_values
from packaging.specifiers import SpecifierSet

from orionis_installer.configuration import (
    PORTS,
    _inline_comment,
    configure_environment,
    configure_pyproject,
    literal_value,
    read_env,
    set_env_value,
    set_literal_env,
    valid_sqlite_path,
)
from orionis_installer.exceptions import CompatibilityError
from orionis_installer.models import Database, InstallationPlan, Stack, Storage


@pytest.mark.parametrize("stack", list(Stack))
@pytest.mark.parametrize("storage", list(Storage))
@pytest.mark.parametrize("database", list(Database))
def test_manifest_driver_extras(
    tmp_path: Path,
    stack: str,
    storage: Storage,
    database: Database,
) -> None:
    """
    Request only the framework extras required by the selected drivers.

    Parameters
    ----------
    tmp_path : Path
        Isolated application directory.
    stack : str
        Public stack identifier.
    storage : Storage
        Requested storage SDK selection.
    database : Database
        Requested database driver selection.

    Returns
    -------
    None
        Check the extras while preserving the original framework version constraints.
    """
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname="template"\nrequires-python=">=3.14"\ndependencies=["orionis>=0.932.0"]\n',
        encoding="utf-8",
    )
    plan = InstallationPlan(
        name="example-app",
        path=tmp_path,
        stack=Stack(stack),
        storage=storage,
        database=database,
    )
    expected: set[str] = set()
    if storage != Storage.LOCAL:
        expected.add("storage" if storage == Storage.ALL else storage.value)
    if database != Database.SQLITE:
        expected.add("database" if database == Database.ALL else database.value)

    requirement = configure_pyproject(tmp_path, plan)

    assert plan.extras == tuple(sorted(expected))
    assert requirement.extras == expected
    assert requirement.name == "orionis"
    constraints = SpecifierSet(">=0.932.0")
    if plan.stack == Stack.INERTIA:
        constraints &= SpecifierSet(">=1.24.0,<2.0")
    assert requirement.specifier == constraints


@pytest.mark.parametrize("database_directory", [False, True])
@pytest.mark.parametrize("database", [value for value in Database if value != Database.ALL])
@pytest.mark.parametrize("winerror", [None, 5, 32, 33])
def test_minimal_environment_supports_database(
    tmp_path: Path,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    winerror: int | None,
    database_directory: bool,
) -> None:
    """
    Generate every concrete database from the skeleton's minimal environment.

    Parameters
    ----------
    tmp_path : Path
        Isolated application directory.
    database : Database
        Concrete connection selected from the installation menu.
    monkeypatch : pytest.MonkeyPatch
        Scoped replacement and retry-delay controls.
    winerror : int or None
        Windows error raised on the first two replacement attempts,
        or no simulated lock.
    database_directory : bool
        Whether the template already includes a SQLite file and its parent directory.

    Returns
    -------
    None
        Check the generated connection fields and the number of replacement attempts.
    """
    replace = os.replace
    attempts = 0
    delays: list[float] = []

    def replace_with_lock(source: Path, destination: Path) -> None:
        """
        Simulate two transient locks without changing the destination.

        Parameters
        ----------
        source : Path
            Temporary file containing the new environment settings.
        destination : Path
            Environment path targeted by the replacement.

        Returns
        -------
        None
            Replace the environment once the simulated lock clears.

        Raises
        ------
        PermissionError
            On either of the first two attempts when a lock is requested.
        """
        nonlocal attempts
        attempts += 1
        if winerror is not None and attempts <= 2:
            error = PermissionError(errno.EACCES, "Environment temporarily locked")
            error.winerror = winerror
            raise error
        replace(source, destination)

    monkeypatch.setattr(os, "replace", replace_with_lock)
    monkeypatch.setattr(time, "sleep", delays.append)
    (tmp_path / "config").mkdir()
    if database_directory:
        (tmp_path / "database").mkdir()
        (tmp_path / "database" / "database.sqlite").write_bytes(b"existing database")
    (tmp_path / ".env.example").write_text(
        'APP_NAME="Orionis"\nAPP_KEY=\nFILESYSTEM_DISK=local\n'
        "DB_CONNECTION=sqlite\nDB_DATABASE=database/database.sqlite\n",
        encoding="utf-8",
    )
    (tmp_path / "config" / "database.py").write_text(
        'default = Env.get("DB_CONNECTION")\n'
        'service = Env.get("DB_SERVICE_NAME")\n'
        "connections = Connections(sqlite=None, mysql=None, pgsql=None, "
        "oracle=None, sqlserver=None, redshift=None)\n",
        encoding="utf-8",
    )
    (tmp_path / "config" / "filesystems.py").write_text(
        'default = Env.get("FILESYSTEM_DISK")\ndisks = Disks(local=None)\n',
        encoding="utf-8",
    )
    plan = InstallationPlan(name="example-app", path=tmp_path, database=database)

    configure_environment(tmp_path, plan)

    values = read_env(tmp_path / ".env")
    assert values["DB_CONNECTION"] == database.value
    assert values["APP_NAME"] == plan.name
    assert f'APP_NAME="{plan.name}"\n' in (tmp_path / ".env").read_text(encoding="utf-8")
    assert "DB_PASSWORD" not in values
    assert not list(tmp_path.glob(".tmp_*"))
    assert delays == ([] if winerror is None else [0.1, 0.2])
    assert not (tmp_path / ".env.example").exists()
    if database == Database.SQLITE:
        assert values["DB_DATABASE"] == "database/database.sqlite"
        assert (tmp_path / "database").is_dir()
        if database_directory:
            assert (tmp_path / "database" / "database.sqlite").read_bytes() == b"existing database"
        else:
            assert not (tmp_path / "database" / "database.sqlite").exists()
    else:
        assert values["DB_HOST"] == "127.0.0.1"
        assert values["DB_USERNAME"] == "configure-me"
        assert f"DB_PORT={PORTS[database]}\n" in (tmp_path / ".env").read_text(encoding="utf-8")
        if database == Database.ORACLE:
            assert values["DB_SERVICE_NAME"] == "configure-me"
            assert "DB_DATABASE" not in values
        else:
            assert values["DB_DATABASE"] == plan.name


@pytest.mark.parametrize(
    ("error_number", "winerror", "expected_attempts"),
    [
        (errno.EACCES, 5, 5),
        (errno.EACCES, 32, 5),
        (errno.EACCES, 33, 5),
        (errno.EACCES, None, 1),
        (errno.ENOSPC, None, 1),
    ],
)
def test_environment_write_preserves_file_on_persistent_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error_number: int,
    winerror: int | None,
    expected_attempts: int,
) -> None:
    """
    Bound Windows retries and propagate other failures without changing the file.

    Parameters
    ----------
    tmp_path : Path
        Isolated directory containing the original environment file.
    monkeypatch : pytest.MonkeyPatch
        Scoped replacement and retry-delay controls.
    error_number : int
        Operating-system error raised on every replacement.
    winerror : int or None
        Optional native Windows error code.
    expected_attempts : int
        Maximum number of replacement attempts for this failure.

    Returns
    -------
    None
        Verify the retry limit, original bytes and removal of temporary files.
    """
    path = tmp_path / ".env"
    original = "# Preserve this comment\nAPP_NAME=original\nAPP_KEY=existing\n"
    path.write_text(original, encoding="utf-8")
    error = OSError(error_number, "Environment write denied")
    if winerror is not None:
        error.winerror = winerror
    attempts = 0
    delays: list[float] = []

    def deny_replacement(source: Path, destination: Path) -> None:
        """
        Keep the original file intact while reporting the same failure.

        Parameters
        ----------
        source : Path
            Temporary file containing the new environment settings.
        destination : Path
            Environment path targeted by the replacement.

        Returns
        -------
        None
            The failed replacement leaves both paths untouched.

        Raises
        ------
        OSError
            On every attempt, using the configured operating system error.
        """
        nonlocal attempts
        assert source.parent == path.parent
        assert destination == path
        attempts += 1
        raise error

    monkeypatch.setattr(os, "replace", deny_replacement)
    monkeypatch.setattr(time, "sleep", delays.append)

    with pytest.raises(OSError) as caught:
        set_literal_env(path, "APP_NAME", "updated")

    assert caught.value is error
    assert attempts == expected_attempts
    assert len(delays) == expected_attempts - 1
    assert path.read_text(encoding="utf-8") == original
    assert not list(tmp_path.glob(".tmp_*"))


@pytest.mark.parametrize("value", [".", "./", "", ":memory:", "../data.sqlite", "file:test"])
def test_sqlite_rejects_nonpersistent_paths(value: str) -> None:
    """
    Reject paths that do not identify a persistent application-local file.

    Parameters
    ----------
    value : str
        Unsafe or non-file SQLite path.

    Returns
    -------
    None
        Verify that the proposed path fails the persistence check.
    """
    assert not valid_sqlite_path(value)


@pytest.mark.parametrize(
    ("database", "port"),
    [
        (Database.SQLITE, None),
        (Database.MYSQL, "3306"),
        (Database.PGSQL, "5432"),
        (Database.ORACLE, "1521"),
        (Database.SQLSERVER, "1433"),
        (Database.REDSHIFT, "5439"),
        (Database.ALL, None),
    ],
)
@pytest.mark.parametrize("storage", list(Storage))
def test_reference_only_skeleton_generates_the_application_environment(
    tmp_path: Path,
    database: Database,
    port: str | None,
    storage: Storage,
) -> None:
    """
    Generate only the active connection settings and leave the full reference intact.

    Parameters
    ----------
    tmp_path : Path
        Isolated root for a skeleton distributing only an environment reference.
    database : Database
        Database driver or aggregate selected in the installer.
    port : str or None
        Default TCP port for a network database.
    storage : Storage
        Storage driver or aggregate selected in the installer.

    Returns
    -------
    None
        Check the active settings, file permissions and original reference contents.
    """
    reference = tmp_path / ".env.reference"
    contents = (
        b'# Application\r\nAPP_NAME="Orionis Application"\r\nAPP_KEY=reference-canary-key\r\n'
        b'APP_DEBUG=True\r\nDB_CONNECTION="sqlite"\r\nDB_DATABASE="database/local.sqlite"\r\n'
        b"DB_HOST=db.example.org\r\nDB_PORT=31337\r\nDB_USERNAME=sample\r\n"
        b"DB_PASSWORD=reference-canary-password\r\nDB_SERVICE_NAME=sample\r\n"
        b'FILESYSTEM_DISK="local"\r\nQUEUE_CONNECTION="sync"\r\nSESSION_DRIVER="memory"\r\n'
        b'MAIL_FROM_NAME="${APP_NAME}"\r\n# MAIL_PASSWORD="reference-canary-mail"\r\n'
        b"S3_SECRET=reference-canary-s3\r\nAZURE_ACCOUNT_KEY=reference-canary-azure\r\n"
        b"GCS_KEY_FILE=reference-canary-gcs\r\nHTTP_CLIENT_ENABLED=True\r\n"
        b'QUEUE_WORKER_BACKOFF="tuple:(0.0,)"\r\n'
    )
    reference.write_bytes(contents)
    plan = InstallationPlan(name="catalog", path=tmp_path, database=database, storage=storage)
    configure_environment(tmp_path, plan)

    environment = tmp_path / ".env"
    active = Database.SQLITE if database == Database.ALL else database
    expected = {
        "APP_NAME": "catalog",
        "APP_KEY": "",
        "DB_CONNECTION": active.value,
        "FILESYSTEM_DISK": Storage.LOCAL.value if storage == Storage.ALL else storage.value,
    }
    if active == Database.SQLITE:
        expected["DB_DATABASE"] = "database/local.sqlite"
        assert (tmp_path / "database").is_dir()
    else:
        assert port is not None
        expected.update(DB_HOST="127.0.0.1", DB_PORT=port, DB_USERNAME="configure-me")
        if active == Database.ORACLE:
            expected["DB_SERVICE_NAME"] = "configure-me"
        else:
            expected["DB_DATABASE"] = "catalog"
    assert read_env(environment) == expected
    assert reference.read_bytes() == contents
    assert b"reference-canary" not in environment.read_bytes()
    if os.name == "posix":
        assert environment.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("stack", list(Stack))
def test_optional_origins_ignore_the_reference_example(tmp_path: Path, stack: Stack) -> None:
    """
    Require explicit opt-in for MCP browser origins and the Vite dev server.

    Parameters
    ----------
    tmp_path : Path
        Disposable project root reflecting the stack's MCP configuration layout.
    stack : Stack
        Official skeleton used to create a project with SQLite and S3.

    Returns
    -------
    None
        Check that example origins stay in the reference file.
    """
    has_mcp = stack in {Stack.BLANK, Stack.MASTER, Stack.SLIM_MCP, Stack.INERTIA}
    if has_mcp:
        (tmp_path / "config").mkdir()
        (tmp_path / "config" / "mcp.py").touch()
    reference = tmp_path / ".env.reference"
    contents = (
        b"APP_NAME=template\nAPP_KEY=\n"
        b"""CORS_ALLOW_ORIGINS="list:['https://reference.example.invalid']"\n"""
        b'INERTIA_DEV_ORIGIN="http://127.0.0.1:5173"\n'
        b"S3_KEY=reference-canary\n"
    )
    reference.write_bytes(contents)
    plan = InstallationPlan(name="catalog", path=tmp_path, stack=stack, storage=Storage.S3)

    configure_environment(tmp_path, plan)

    expected = {
        "APP_NAME": "catalog",
        "APP_KEY": "",
        "DB_CONNECTION": "sqlite",
        "DB_DATABASE": "database/database.sqlite",
        "FILESYSTEM_DISK": "s3",
    }
    if has_mcp:
        expected["CORS_ALLOW_ORIGINS"] = "list:[]"
    assert read_env(tmp_path / ".env") == expected
    assert b"reference.example.invalid" not in (tmp_path / ".env").read_bytes()
    assert reference.read_bytes() == contents


def test_incomplete_reference_does_not_create_an_environment(tmp_path: Path) -> None:
    """
    Reject a reference without the required application bindings.

    Parameters
    ----------
    tmp_path : Path
        Temporary project containing an incomplete reference file.

    Returns
    -------
    None
        Verify that validation leaves the incomplete reference untouched.
    """
    reference = tmp_path / ".env.reference"
    reference.write_bytes(b"APP_NAME=template\n")
    with pytest.raises(CompatibilityError, match="required verified key"):
        configure_environment(tmp_path, InstallationPlan(name="catalog", path=tmp_path))

    assert not (tmp_path / ".env").exists()
    assert reference.read_bytes() == b"APP_NAME=template\n"


@pytest.mark.parametrize("filename", [".env.example", "env.example", "both"])
@pytest.mark.parametrize("has_reference", [True, False])
def test_legacy_example_supplies_sqlite_path_and_retains_reference(
    tmp_path: Path, filename: str, has_reference: bool
) -> None:
    """
    Use the preferred legacy path and retain a byte-identical reference.

    Parameters
    ----------
    tmp_path : Path
        Isolated application directory.
    filename : str
        Preferred, legacy, or duplicate equivalent template filenames.
    has_reference : bool
        Whether a separate reference already specifies a different database path.

    Returns
    -------
    None
        Check the chosen database path and removal of obsolete example files.
    """
    original = (
        b'APP_NAME=Template\r\nAPP_KEY="legacy-canary"\r\nDB_DATABASE=var/legacy.sqlite\r\n'
        b"CACHE_STORE=file\r\nQUEUE_CONNECTION=database\r\n# MAIL_PASSWORD=legacy-canary\r\n"
    )
    examples = (".env.example", "env.example") if filename == "both" else (filename,)
    for example in examples:
        (tmp_path / example).write_bytes(original)
    reference = tmp_path / ".env.reference"
    full = b"APP_NAME=Reference\r\nAPP_KEY=\r\nDB_DATABASE=var/reference.sqlite\r\nS3_BUCKET=\r\n"
    if has_reference:
        reference.write_bytes(full)

    configure_environment(tmp_path, InstallationPlan(name="example-app", path=tmp_path))

    path = tmp_path / ".env"
    assert read_env(path) == {
        "APP_NAME": "example-app",
        "APP_KEY": "",
        "DB_CONNECTION": "sqlite",
        "DB_DATABASE": "var/legacy.sqlite",
        "FILESYSTEM_DISK": "local",
    }
    assert b"legacy-canary" not in path.read_bytes()
    assert reference.read_bytes() == (full if has_reference else original)
    assert not (tmp_path / ".env.example").exists()
    assert not (tmp_path / "env.example").exists()
    assert not list(tmp_path.glob(".tmp_*"))


def test_conflicting_legacy_examples_preserve_all_inputs(tmp_path: Path) -> None:
    """
    Reject ambiguous templates before publishing either environment file.

    Parameters
    ----------
    tmp_path : Path
        Project root containing incompatible legacy SQLite paths.

    Returns
    -------
    None
        Compare every original file with the contents after the rejected conversion.
    """
    plan = InstallationPlan(name="catalog", path=tmp_path)
    original = {
        ".env.example": b"APP_NAME=template\nAPP_KEY=\nDB_DATABASE=first.sqlite\n",
        "env.example": b"APP_NAME=template\nAPP_KEY=\nDB_DATABASE=second.sqlite\n",
    }
    for name, content in original.items():
        (tmp_path / name).write_bytes(content)

    with pytest.raises(CompatibilityError, match="ambiguous"):
        configure_environment(tmp_path, plan)

    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == original


@pytest.mark.parametrize(
    "storage_key",
    ["S3_KEY", "AWS_ACCESS_KEY_ID", "AZURE_ACCOUNT_KEY", "GCS_KEY_FILE"],
)
def test_followup_credentials_preserve_groups_and_original_content(
    tmp_path: Path,
    storage_key: str,
) -> None:
    """
    Keep connection updates grouped without rewriting unrelated dotenv content.

    Parameters
    ----------
    tmp_path : Path
        Isolated directory containing an environment file.
    storage_key : str
        Provider-specific credential belonging to the storage block.

    Returns
    -------
    None
        Check the updated fields, surrounding comments and original line endings.
    """
    path = tmp_path / ".env"
    multiline = 'CUSTOM_TEXT="first\r\nsecond # kept"\r\n'
    original = (
        "# Local settings\r\nAPP_NAME=demo\r\nAPP_KEY=\r\n\r\n"
        "# Database\r\nexport DB_CONNECTION=sqlite # selected driver\r\n"
        "DB_DATABASE='database/database.sqlite'\r\n"
        "DB_PASSWORD='previous\r\nvalue' # editable credential\r\n\r\n"
        "# Storage\r\nFILESYSTEM_DISK=local\r\nS3_BUCKET=uploads\r\n\r\n"
        "# Logs\r\nLOG_CHANNEL=single\r\n\r\n" + multiline + "MANUAL_VALUE=${APP_NAME}\r\n"
    )
    path.write_bytes(original.encode("utf-8"))
    secret = "contraseña 'quoted' ${APP_NAME} \\ # literal\nsecond line"

    set_literal_env(path, "DB_PASSWORD", secret)
    set_env_value(path, "DB_PORT", "5432", quote_mode="never")
    set_env_value(path, "DB_CONNECTION", "pgsql")
    set_literal_env(path, storage_key, secret)

    result = path.read_bytes().decode("utf-8")
    values = read_env(path)
    assert literal_value(values["DB_PASSWORD"]) == secret
    assert literal_value(values[storage_key]) == secret
    assert values["DB_PORT"] == "5432"
    assert values["MANUAL_VALUE"] == "${APP_NAME}"
    assert 'export DB_CONNECTION="pgsql" # selected driver\r\n' in result
    assert "DB_DATABASE='database/database.sqlite'\r\n" in result
    assert " # editable credential\r\n" in result
    assert "previous" not in result
    assert result.index("DB_DATABASE=") < result.index("DB_PASSWORD=")
    assert result.index("DB_PASSWORD=") < result.index("DB_PORT=")
    assert result.index("DB_PORT=") < result.index("# Storage")
    assert result.index("S3_BUCKET=") < result.index(storage_key + "=")
    assert result.index(storage_key + "=") < result.index("# Logs")
    assert multiline in result
    assert result.startswith("# Local settings\r\nAPP_NAME=demo\r\nAPP_KEY=\r\n\r\n")
    assert result.count("\n") == result.count("\r\n")


@pytest.mark.parametrize(
    ("raw", "comment"),
    [
        ("APP=plain  # comment\r\n", "# comment"),
        ("APP=plain\t# comment\n", "# comment"),
        ("APP=plain#literal\n", ""),
        ("APP=plain \v#literal\n", ""),
        ("APP=plain\r\n# next line\n", ""),
        ("APP= # comment\n", "# comment"),
        ("APP=#literal\n", ""),
        ('APP="text # inside" # comment\n', "# comment"),
        ("APP=plain # first # second\n", "# first # second"),
        pytest.param("APP=plain" + " " * 100_000 + "tail\n", "", id="long-whitespace"),
    ],
)
def test_inline_comments_preserve_dotenv_boundaries(raw: str, comment: str) -> None:
    """
    Keep literal hashes and line boundaries distinct from trailing comments.

    Parameters
    ----------
    raw : str
        Original dotenv assignment, including long whitespace without a comment.
    comment : str
        Expected trailing comment, or an empty string when absent.

    Returns
    -------
    None
        Compare the extracted comment with the expected dotenv suffix.
    """
    assert _inline_comment(raw) == comment


def test_missing_block_precedes_next_section_comment(tmp_path: Path) -> None:
    """
    Keep section comments attached when inserting a previously absent block.

    Parameters
    ----------
    tmp_path : Path
        Isolated directory containing an environment file.

    Returns
    -------
    None
        Check the position of the inserted settings relative to the next section.
    """
    path = tmp_path / ".env"
    path.write_text("APP_KEY=\n\n# Logging settings\nLOG_CHANNEL=single\n", encoding="utf-8")

    set_env_value(path, "FILESYSTEM_DISK", "local")

    assert path.read_text(encoding="utf-8") == (
        'APP_KEY=\n\nFILESYSTEM_DISK="local"\n\n# Logging settings\nLOG_CHANNEL=single\n'
    )


@pytest.mark.parametrize("existing_environment", [False, True])
def test_generation_failure_preserves_templates_and_previous_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    existing_environment: bool,
) -> None:
    """
    Retain templates and existing secrets when an atomic replacement fails.

    Parameters
    ----------
    tmp_path : Path
        Isolated directory containing template inputs.
    monkeypatch : pytest.MonkeyPatch
        Scoped operating-system failure injection.
    existing_environment : bool
        Whether a prior environment must remain byte-for-byte intact.

    Returns
    -------
    None
        Verify that failed publication leaves the previous inputs available for retry.
    """
    original = b"APP_NAME=Template\nAPP_KEY=\n"
    reference = b"# reference\nDB_CONNECTION=sqlite\n"
    (tmp_path / ".env.example").write_bytes(original)
    (tmp_path / ".env.reference").write_bytes(reference)
    path = tmp_path / ".env"
    if existing_environment:
        path.write_bytes(b"APP_KEY=existing-secret\n")

    def deny_replacement(source: Path, destination: Path) -> None:
        """
        Fail before replacing any environment content.

        Parameters
        ----------
        source : Path
            Temporary file containing the new environment settings.
        destination : Path
            Environment path targeted by the replacement.

        Returns
        -------
        None
            The simulated disk failure prevents publication.

        Raises
        ------
        OSError
            On every attempt to simulate exhausted disk space.
        """
        assert source.parent == path.parent
        assert destination == path
        raise OSError(errno.ENOSPC, "No storage available")

    monkeypatch.setattr(os, "replace", deny_replacement)
    with pytest.raises(OSError):
        configure_environment(tmp_path, InstallationPlan(name="example-app", path=tmp_path))

    assert (tmp_path / ".env.example").read_bytes() == original
    assert (tmp_path / ".env.reference").read_bytes() == reference
    if existing_environment:
        assert path.read_bytes() == b"APP_KEY=existing-secret\n"
    else:
        assert not path.exists()
    assert not list(tmp_path.glob(".tmp_*"))


@pytest.mark.parametrize("database", ["", "../unsafe.sqlite", ":memory:"])
def test_invalid_sqlite_template_does_not_publish_environment(
    tmp_path: Path,
    database: str,
) -> None:
    """
    Validate template database paths before publishing the environment.

    Parameters
    ----------
    tmp_path : Path
        Isolated application directory.
    database : str
        Invalid SQLite filename provided by the template.

    Returns
    -------
    None
        Check that the invalid path leaves the example available for correction.
    """
    original = f"APP_NAME=Template\nAPP_KEY=\nDB_DATABASE={database}\n"
    (tmp_path / ".env.example").write_text(original, encoding="utf-8")

    with pytest.raises(CompatibilityError):
        configure_environment(tmp_path, InstallationPlan(name="example-app", path=tmp_path))

    assert not (tmp_path / ".env").exists()
    assert (tmp_path / ".env.example").read_text(encoding="utf-8") == original


@pytest.mark.parametrize(
    "key",
    [
        "DB_PASSWORD\nAPP_KEY",
        "export KEY",
        "KEY=bad",
        "",
        "1APP",
        "\u00c5PP",
        "APP_\u00e9",
        "APP_\u0661",
    ],
)
def test_invalid_environment_key_does_not_change_file(tmp_path: Path, key: str) -> None:
    """
    Reject malformed keys before writing an environment file.

    Parameters
    ----------
    tmp_path : Path
        Isolated application directory.
    key : str
        Invalid or nonportable key that must not become an assignment.

    Returns
    -------
    None
        Compare the environment bytes before and after the rejected write.
    """
    path = tmp_path / ".env"
    original = b"APP_KEY=existing\n"
    path.write_bytes(original)

    with pytest.raises(ValueError, match="Invalid environment key"):
        set_literal_env(path, key, "secret")

    assert path.read_bytes() == original


@pytest.mark.parametrize("key", ["_", "APP9", "_APP_1"])
def test_portable_environment_keys_are_supported(tmp_path: Path, key: str) -> None:
    """
    Accept ASCII letters, digits, and underscores in portable environment keys.

    Parameters
    ----------
    tmp_path : Path
        Isolated directory containing an empty environment file.
    key : str
        Valid ASCII key with an alphabetic or underscore first character.

    Returns
    -------
    None
        Verify that the saved value can be read through the supplied key.
    """
    path = tmp_path / ".env"
    path.write_text("", encoding="utf-8")

    set_env_value(path, key, "value")

    assert read_env(path)[key] == "value"


@pytest.mark.parametrize(
    ("value", "quoted"),
    [
        ("", '""'),
        ("local", '"local"'),
        ("example-app", '"example-app"'),
        ("O'Reilly", '"O\'Reilly"'),
        ('say "hello"', "'say \"hello\"'"),
        ('it\'s "quoted"', '"it\'s \\"quoted\\""'),
        (r"C:\temp\new", r'"C:\\temp\\new"'),
        ("ends\\", r'"ends\\"'),
        (r"two\\slashes", r'"two\\\\slashes"'),
        ('ends "quoted"\\', "'ends \"quoted\"\\\\'"),
        ("first\nsecond", '"first\nsecond"'),
        (" text # hash ", '" text # hash "'),
    ],
)
def test_environment_writer_prefers_double_quotes(
    tmp_path: Path,
    value: str,
    quoted: str,
) -> None:
    """
    Round-trip values with double quotes unless single quotes avoid escaping.

    Parameters
    ----------
    tmp_path : Path
        Isolated directory containing the environment file.
    value : str
        Text containing representative quotes, backslashes, or whitespace.
    quoted : str
        Exact serialized value including its preferred delimiters.

    Returns
    -------
    None
        Check both the exact assignment and the value read back from disk.
    """
    path = tmp_path / ".env"
    path.write_text("", encoding="utf-8")

    set_env_value(path, "CUSTOM_TEXT", value)

    assert path.read_text(encoding="utf-8") == f"CUSTOM_TEXT={quoted}\n"
    assert read_env(path)["CUSTOM_TEXT"] == value


@pytest.mark.parametrize(
    ("value", "quote_mode", "stored"),
    [
        ("simple", "auto", "simple"),
        ("with spaces", "auto", '"with spaces"'),
        ('say "hello"', "auto", "'say \"hello\"'"),
        ("", "auto", '""'),
        ("5432", "never", "5432"),
        ("local", "never", "local"),
    ],
)
def test_environment_quoting_modes_remain_supported(
    tmp_path: Path,
    value: str,
    quote_mode: str,
    stored: str,
) -> None:
    """
    Preserve automatic and unquoted assignments under the shared quoting policy.

    Parameters
    ----------
    tmp_path : Path
        Isolated directory containing the environment file.
    value : str
        Value to serialize under an explicit quoting mode.
    quote_mode : str
        Existing automatic or unquoted policy.
    stored : str
        Exact expected representation of the value.

    Returns
    -------
    None
        Compare the stored representation and decoded text for the requested policy.
    """
    path = tmp_path / ".env"
    path.write_text("", encoding="utf-8")

    set_env_value(path, "CUSTOM_TEXT", value, quote_mode=quote_mode)

    assert path.read_text(encoding="utf-8") == f"CUSTOM_TEXT={stored}\n"
    assert read_env(path)["CUSTOM_TEXT"] == value


def test_invalid_quoting_mode_does_not_change_environment(tmp_path: Path) -> None:
    """
    Reject unknown quoting policies without changing the environment file.

    Parameters
    ----------
    tmp_path : Path
        Isolated directory containing the original environment file.

    Returns
    -------
    None
        Verify that the unsupported policy leaves the original bytes intact.
    """
    path = tmp_path / ".env"
    original = b"APP_KEY=existing\n"
    path.write_bytes(original)

    with pytest.raises(ValueError, match="Invalid environment quoting policy"):
        set_env_value(path, "APP_KEY", "updated", quote_mode="invalid")

    assert path.read_bytes() == original


@pytest.mark.parametrize("database", [Database.SQLITE, Database.PGSQL])
@pytest.mark.parametrize(
    ("name", "stored"),
    [
        ("orionis-mcp", "orionis-mcp"),
        ("example.app", "example.app"),
        ("123", "str:123"),
        ("3.14", "str:3.14"),
        ("1e3", "str:1e3"),
        ("0xFF", "str:0xFF"),
        ("1j", "str:1j"),
        ("True", "str:True"),
        ("false", "str:false"),
        ("None", "str:None"),
        ("null", "str:null"),
        ("NaN", "str:NaN"),
        ("nil", "str:nil"),
    ],
)
def test_application_name_is_readable_without_changing_its_type(
    tmp_path: Path,
    name: str,
    stored: str,
    database: Database,
) -> None:
    """
    Keep application and database names readable without automatic type coercion.

    Parameters
    ----------
    tmp_path : Path
        Isolated application directory.
    name : str
        Valid application name, including numeric and sentinel-like names.
    stored : str
        Plain name or the string-prefixed representation required by Orionis.
    database : Database
        Connection whose database name may be derived from the application name.

    Returns
    -------
    None
        Check the stored names and their decoded string values.
    """
    (tmp_path / ".env.example").write_text("APP_NAME=Template\nAPP_KEY=\n", encoding="utf-8")

    configure_environment(tmp_path, InstallationPlan(name=name, path=tmp_path, database=database))

    path = tmp_path / ".env"
    assert f'APP_NAME="{stored}"\n' in path.read_text(encoding="utf-8")
    assert read_env(path)["APP_NAME"] == stored
    assert literal_value(read_env(path)["APP_NAME"]) == name
    if database != Database.SQLITE:
        assert read_env(path)["DB_DATABASE"] == stored
        assert literal_value(read_env(path)["DB_DATABASE"]) == name


def test_user_credentials_remain_literal_when_dotenv_expands_template_values(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    Preserve user credentials through dotenv interpolation and Orionis decoding.

    Parameters
    ----------
    tmp_path : Path
        Isolated directory containing the environment file.
    monkeypatch : pytest.MonkeyPatch
        Scoped process environment distinguishing raw text from dotenv interpolation.

    Returns
    -------
    None
        Compare decoded credentials with the original text after interpolation.
    """
    path = tmp_path / ".env"
    path.write_text('MAIL_FROM_NAME="${APP_NAME}"\n', encoding="utf-8")
    monkeypatch.setenv("APP_NAME", "expanded-by-dotenv")
    monkeypatch.delenv("DB_PASSWORD", raising=False)
    secret = 'it\'s "quoted" ${APP_NAME} \\ # literal'

    set_literal_env(path, "DB_PASSWORD", secret)

    loaded = dotenv_values(path)
    assert loaded["MAIL_FROM_NAME"] == "expanded-by-dotenv"
    assert loaded["DB_PASSWORD"] == read_env(path)["DB_PASSWORD"]
    assert literal_value(loaded["DB_PASSWORD"]) == secret
    assert "DB_PASSWORD" not in os.environ


@pytest.mark.parametrize(
    "value",
    [
        "",
        "123",
        "3.14",
        "false",
        "null",
        "[1, 2]",
        "base64:c2VjcmV0",
        "str:secret",
        "int:42",
        "BOOL:false",
        "float:invalid",
        "list:[1]",
        "tuple:(1,)",
        "set:{1}",
        "DiCt :{}",
        "path:dir/file",
    ],
)
def test_literal_credentials_preserve_string_types(tmp_path: Path, value: str) -> None:
    """
    Use a readable string marker only when Orionis would interpret literal text.

    Parameters
    ----------
    tmp_path : Path
        Isolated directory containing the environment file.
    value : str
        Credential resembling a typed value or a supported Orionis type prefix.

    Returns
    -------
    None
        Check that the stored marker preserves the original credential as text.
    """
    path = tmp_path / ".env"
    path.write_text("", encoding="utf-8")

    set_literal_env(path, "DB_PASSWORD", value)

    assert path.read_text(encoding="utf-8") == f'DB_PASSWORD="str:{value}"\n'
    assert literal_value(read_env(path)["DB_PASSWORD"]) == value


@pytest.mark.parametrize("value", ["  INT:42", " false ", " 12", "   "])
def test_literal_credentials_keep_significant_leading_space(tmp_path: Path, value: str) -> None:
    """
    Preserve leading whitespace in credentials that Orionis would cast.

    Parameters
    ----------
    tmp_path : Path
        Directory containing a disposable dotenv file.
    value : str
        Synthetic credential whose first characters must survive decoding.

    Returns
    -------
    None
        Check that decoding recovers every leading space in the credential.
    """
    path = tmp_path / ".env"
    path.touch()
    set_literal_env(path, "DB_PASSWORD", value)
    stored = dotenv_values(path)["DB_PASSWORD"]
    assert stored is not None
    assert stored.startswith("base64:")
    assert literal_value(stored) == value


@pytest.mark.parametrize(
    ("stored", "value"),
    [("base64:c2VjcmV0", "secret"), ("str:123", "123"), ("direct", "direct")],
)
def test_existing_literal_values_remain_readable(stored: str, value: str) -> None:
    """
    Retain read compatibility with existing environments after changing writes.

    Parameters
    ----------
    stored : str
        Existing direct or explicitly typed environment value.
    value : str
        Expected decoded text without changing its contents.

    Returns
    -------
    None
        Compare the decoded legacy representation with its original value.
    """
    assert literal_value(stored) == value
