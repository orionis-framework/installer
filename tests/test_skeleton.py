"""
Validate real skeleton branches without using external application services.
"""

import ast
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
import pytest
import tomlkit
from packaging.specifiers import SpecifierSet
from orionis_installer.configuration import (
    config_contract,
    configure_environment,
    configure_pyproject,
    ensure_gitignore,
    literal_value,
    orionis_requirement,
    read_env,
)
from orionis_installer.exceptions import CompatibilityError
from orionis_installer.installer import (
    CONFIG_PROBE,
    Installer,
    probe_json,
    project_python,
    verify_configuration,
)
from orionis_installer.models import (
    SKELETONS,
    Database,
    Frontend,
    InstallationPlan,
    PostInstallOptions,
    Stack,
    State,
    Storage,
)
from orionis_installer.post_install import connection_ready, connection_values, run_post_install
from orionis_installer.prerequisites import check_prerequisites
from orionis_installer.processes import Runner
from orionis_installer.skeleton import validate_inertia_client, validate_tree
from orionis_installer.ui import UI

STORAGE_SELECTIONS = [(value, None) for value in Storage] + [
    (Storage.ALL, value) for value in Storage if value != Storage.ALL
]
DATABASE_SELECTIONS = [(value, None) for value in Database] + [
    (Database.ALL, value) for value in Database if value != Database.ALL
]


# Audit directory names are also the stable pytest IDs for all ten branches.
CLIENTS = {
    "inertia": Frontend.VUE,
    "inertia_react": Frontend.REACT,
    "inertia_svelte": Frontend.SVELTE,
}
BRANCHES = {name: source.branch for name, source in SKELETONS.items()}


def _stack(name: str) -> Stack:
    """
    Map a checkout identifier to the corresponding CLI stack.

    Parameters
    ----------
    name : str
        Checkout identifier from the skeleton catalog.

    Returns
    -------
    Stack
        Shared Inertia stack for frontend branches or the named standalone stack.

    Raises
    ------
    ValueError
        If the identifier matches neither a frontend nor a stack.
    """
    return Stack.INERTIA if name in CLIENTS else Stack(name)


@pytest.fixture(scope="session")
def skeleton_roots() -> dict[str, Path]:
    """
    Check every configured audit checkout before running the real matrix.

    Returns
    -------
    dict[str, Path]
        Read-only checkouts indexed by their public stack identifiers.
    """
    root = os.environ.get("ORIONIS_SKELETON_AUDIT")
    if not root:
        pytest.skip("Set ORIONIS_SKELETON_AUDIT to downloaded stack directories")
    paths = {name: Path(root) / name for name in BRANCHES}
    missing = [f"{stack} ({BRANCHES[stack]})" for stack, path in paths.items() if not path.is_dir()]
    if missing:
        pytest.exit(
            f"ORIONIS_SKELETON_AUDIT is incomplete at {root}: missing {', '.join(missing)}. "
            "Download every catalog branch before running the skeleton audit.",
            returncode=2,
        )
    return paths


@pytest.fixture(params=list(BRANCHES), scope="session")
def skeleton_root(request: pytest.FixtureRequest, skeleton_roots: dict[str, Path]) -> Path:
    """
    Locate a checked skeleton branch for read-only inspection.

    Parameters
    ----------
    request : pytest.FixtureRequest
        Stack selected for this fixture invocation.
    skeleton_roots : dict[str, Path]
        Complete set of separately downloaded catalog branches.

    Returns
    -------
    Path
        Downloaded branch under the explicitly configured audit directory.
    """
    return skeleton_roots[request.param]


def test_incomplete_skeleton_audit_fails_once(tmp_path: Path) -> None:
    """
    Report missing branches once instead of repeating every matrix setup error.

    Parameters
    ----------
    tmp_path : Path
        Incomplete audit directory reproducing the original release checkout set.

    Returns
    -------
    None
        Check the audit exit code and the collected list of missing branches.
    """
    (tmp_path / Stack.BLANK.value).mkdir()
    (tmp_path / Stack.SSR.value).mkdir()
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            f"{Path(__file__).resolve()}::test_real_skeleton_structure",
            "-q",
            "-p",
            "no:cacheprovider",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=os.environ | {"ORIONIS_SKELETON_AUDIT": str(tmp_path), "PYTEST_ADDOPTS": ""},
    )
    output = result.stdout + result.stderr
    assert result.returncode == 2, output
    for stack, branch in BRANCHES.items():
        if stack not in {Stack.BLANK, Stack.SSR}:
            assert f"{stack} ({branch})" in output
    assert "ERROR at setup" not in output


@pytest.mark.parametrize("storage,default_storage", STORAGE_SELECTIONS)
@pytest.mark.parametrize("database,default_database", DATABASE_SELECTIONS)
def test_real_environment_matrix(
    skeleton_root: Path,
    tmp_path: Path,
    storage: Storage,
    default_storage: Storage | None,
    database: Database,
    default_database: Database | None,
) -> None:
    """
    Generate each menu combination from the environment shipped by each stack.

    Parameters
    ----------
    skeleton_root : Path
        Read-only downloaded branch.
    tmp_path : Path
        Owned staging directory receiving configuration copies.
    storage : Storage
        Requested storage SDK selection.
    default_storage : Storage or None
        Concrete default when all storage SDKs are requested.
    database : Database
        Requested database driver selection.
    default_database : Database or None
        Concrete default when all database drivers are requested.

    Returns
    -------
    None
        Compare the generated files and driver settings with the selected combination.
    """
    shutil.copytree(skeleton_root / "config", tmp_path / "config")
    if (skeleton_root / "database").is_dir():
        (tmp_path / "database").mkdir()
    for name in ("pyproject.toml", ".env.reference", ".gitignore"):
        shutil.copyfile(skeleton_root / name, tmp_path / name)
    for name in (".env.example", "env.example"):
        if (skeleton_root / name).is_file():
            shutil.copyfile(skeleton_root / name, tmp_path / name)
    reference = (tmp_path / ".env.reference").read_bytes()
    original_requirement = orionis_requirement(
        tomlkit.parse((tmp_path / "pyproject.toml").read_text(encoding="utf-8")),
    )
    plan = InstallationPlan(
        name="matrix-example",
        path=tmp_path,
        storage=storage,
        database=database,
        default_storage=default_storage,
        default_database=default_database,
        stack=_stack(skeleton_root.name),
        frontend=CLIENTS.get(skeleton_root.name),
    )
    requirement = configure_pyproject(tmp_path, plan)
    configure_environment(tmp_path, plan)
    ensure_gitignore(tmp_path)
    values = read_env(tmp_path / ".env")
    assert values["FILESYSTEM_DISK"] == plan.activeStorage.value
    assert values["DB_CONNECTION"] == plan.activeDatabase.value
    assert values["APP_NAME"] == plan.name
    expected_keys = {"APP_NAME", "APP_KEY", "DB_CONNECTION", "FILESYSTEM_DISK"}
    expected_keys.add(
        "DB_SERVICE_NAME" if plan.activeDatabase == Database.ORACLE else "DB_DATABASE"
    )
    if plan.activeDatabase != Database.SQLITE:
        expected_keys.update(("DB_HOST", "DB_PORT", "DB_USERNAME"))
    if (skeleton_root / "config" / "mcp.py").is_file():
        expected_keys.add("CORS_ALLOW_ORIGINS")
        assert values["CORS_ALLOW_ORIGINS"] == "list:[]"
    assert set(values) == expected_keys
    assert values["APP_KEY"] == ""
    assert requirement.extras.issuperset(plan.extras)
    expected_specifier = original_requirement.specifier
    if plan.stack == Stack.INERTIA:
        expected_specifier &= SpecifierSet(">=1.24.0,<2.0")
    written = orionis_requirement(
        tomlkit.parse((tmp_path / "pyproject.toml").read_text(encoding="utf-8")),
    )
    assert written == requirement
    assert written.specifier == expected_specifier
    assert requirement.marker == original_requirement.marker
    assert not (tmp_path / ".env.example").exists()
    assert (tmp_path / ".env.reference").read_bytes() == reference
    assert values.get("DB_PASSWORD") is None
    ready = connection_ready(connection_values(tmp_path))
    assert ready == (plan.activeDatabase == Database.SQLITE)
    assert (tmp_path / ".gitignore").read_text(encoding="utf-8").endswith("!uv.lock\n")


def test_real_skeleton_structure(skeleton_root: Path) -> None:
    """
    Check every Python file's syntax and the separated route bootstrap contract.

    Parameters
    ----------
    skeleton_root : Path
        Read-only downloaded branch to inspect.

    Returns
    -------
    None
        Check source syntax and required stack files in the downloaded tree.
    """
    validate_tree(skeleton_root)
    if skeleton_root.name in CLIENTS:
        validate_inertia_client(skeleton_root, CLIENTS[skeleton_root.name])
        for name in (
            "clients",
            "resources/vite",
            "resources/vite.mjs",
            "bootstrap/frontend.py",
            "app/http/controllers/asset_controller.py",
            "ssr-production.mjs",
        ):
            assert not (skeleton_root / name).exists(), name
    for path in skeleton_root.rglob("*.py"):
        ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    tree = ast.parse((skeleton_root / "bootstrap" / "app.py").read_text(encoding="utf-8"))
    routing = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "withRouting"
    ]
    if skeleton_root.name == Stack.SLIM_WORKER.value:
        assert not routing
        schedules = [
            call
            for call in ast.walk(tree)
            if isinstance(call, ast.Call)
            and isinstance(call.func, ast.Attribute)
            and call.func.attr == "withScheduler"
        ]
        assert len(schedules) == 1
        assert [ast.unparse(arg) for arg in schedules[0].args] == ["Scheduler"]
        assert (skeleton_root / "app/console/scheduler.py").is_file()
        return
    assert len(routing) == 1
    paths = {
        keyword.arg: keyword.value.value
        for keyword in routing[0].keywords
        if isinstance(keyword.value, ast.Constant)
    }
    kinds = {
        Stack.MASTER: {"web", "api", "console", "websocket", "ai"},
        Stack.BLANK: {"web", "api", "console", "websocket", "ai"},
        Stack.SSR: {"web", "api", "console"},
        Stack.SLIM_API: {"api"},
        Stack.SLIM_MCP: {"ai"},
        Stack.SLIM_REALTIME: {"websocket"},
        Stack.INERTIA: {"web", "api", "console", "websocket", "ai", "inertia"},
    }[_stack(skeleton_root.name)]
    if skeleton_root.name == Stack.SLIM_API.value:
        assert paths.pop("docs") == "/docs"
    assert set(paths) == kinds | {"health"}
    assert paths["health"] == "/up"
    for kind in kinds:
        file = "pages" if kind == "inertia" else kind
        route_path = paths[kind]
        assert isinstance(route_path, str)
        assert route_path == f"routes/{file}.py"
        assert (skeleton_root / route_path).is_file()


@pytest.mark.parametrize("frontend", list(Frontend))
def test_inertia_entry_survives_a_fresh_clone(
    tmp_path: Path, skeleton_roots: dict[str, Path], frontend: Frontend
) -> None:
    """
    Match the tracked Inertia entry to Vite after dropping the private environment.

    Parameters
    ----------
    tmp_path : Path
        Disposable generated application.
    skeleton_roots : dict[str, Path]
        Original stack checkouts.
    frontend : Frontend
        Selected frontend adapter.

    Returns
    -------
    None
        Check the tracked frontend entry point and its matching page components.
    """
    original = skeleton_roots[next(key for key, value in CLIENTS.items() if value == frontend)]
    shutil.copytree(
        original,
        tmp_path,
        ignore=shutil.ignore_patterns(".git"),
        dirs_exist_ok=True,
    )
    validate_inertia_client(tmp_path, frontend)
    plan = InstallationPlan("workspace", tmp_path, stack=Stack.INERTIA, frontend=frontend)
    configure_environment(tmp_path, plan)
    (tmp_path / ".env").unlink()
    entry = "resources/js/app.tsx" if frontend == Frontend.REACT else "resources/js/app.ts"
    assert (tmp_path / entry).is_file()
    extension = "tsx" if frontend == Frontend.REACT else frontend.value
    layout = tmp_path / f"resources/js/Layouts/AppLayout.{extension}"
    assert '<main id="content"' in layout.read_text(encoding="utf-8")
    assert "layout: () => AppLayout" in (tmp_path / entry).read_text(encoding="utf-8")
    for directory in ("Components", "Pages"):
        folder = Path("resources/js") / directory
        expected = {p.stem for p in (skeleton_roots[Stack.INERTIA] / folder).glob("*.vue")}
        selected = list((tmp_path / folder).glob(f"*.{extension}"))
        assert {p.stem for p in selected} == expected
        assert all("<main" not in page.read_text(encoding="utf-8") for page in selected)
    vite = (tmp_path / "vite.config.ts").read_text(encoding="utf-8")
    assert "@orionis-framework/vite-plugin/inertia" in vite
    assert f"{frontend.value}()" in vite
    assert (f"entry: '{entry}'" in vite) == (frontend == Frontend.REACT)
    assert not (tmp_path / "resources/vite").exists()
    package = json.loads((tmp_path / "package.json").read_bytes())
    packages = json.loads((tmp_path / "package-lock.json").read_bytes())["packages"]
    assert packages[""]["devDependencies"] == package["devDependencies"]
    plugin = "@orionis-framework/vite-plugin"
    locked = packages[f"node_modules/{plugin}"]
    assert package["devDependencies"][plugin] == locked["version"] == "1.0.0"
    assert locked["integrity"].startswith("sha512-")
    assert locked["resolved"].startswith(f"https://registry.npmjs.org/{plugin}/-/")
    options = json.loads((tmp_path / "tsconfig.json").read_bytes())["compilerOptions"]
    assert "allowImportingTsExtensions" not in options
    assert options["noEmit"] is True
    document = "resources/views/app.html"
    assert (tmp_path / document).read_bytes() == (original / document).read_bytes()
    reference = (tmp_path / ".env.reference").read_text(encoding="utf-8")
    assert f'# INERTIA_ENTRY="{entry}"' in reference.splitlines()
    config = ast.parse((tmp_path / "config/inertia.py").read_text(encoding="utf-8"))
    defaults = [
        ast.literal_eval(node.args[1])
        for node in ast.walk(config)
        if isinstance(node, ast.Call)
        and ast.unparse(node.func) == "Env.get"
        and len(node.args) == 2
        and ast.literal_eval(node.args[0]) == "INERTIA_ENTRY"
    ]
    assert defaults == [entry]


@pytest.mark.parametrize("frontend", list(Frontend))
@pytest.mark.parametrize(
    "invalid",
    [
        "other",
        "mixed",
        "missing",
        "syntax",
        "dependency",
        "plugin",
        "hash",
        "local",
        "link",
        "hook",
        "redirect",
        "missing_dev",
        "url",
    ],
)
def test_invalid_inertia_checkout(
    tmp_path: Path, skeleton_roots: dict[str, Path], frontend: Frontend, invalid: str
) -> None:
    """
    Reject incomplete, mixed or redirected clients without rewriting their manifests.

    Parameters
    ----------
    tmp_path : Path
        Parent of the private client copy used for mutation.
    skeleton_roots : dict[str, Path]
        Read-only checkouts indexed by catalog identifier.
    frontend : Frontend
        Client selected for the original checkout.
    invalid : str
        Client mismatch or invalid dependency setting to introduce.

    Returns
    -------
    None
        Compare both package files before and after the expected validation failure.
    """
    name = next(key for key, value in CLIENTS.items() if value == frontend)
    root = tmp_path / "client"
    shutil.copytree(skeleton_roots[name], root, ignore=shutil.ignore_patterns(".git"))
    manifest = root / "package.json"
    lock = root / "package-lock.json"
    package = json.loads(manifest.read_bytes())
    data = json.loads(lock.read_bytes())
    plugin = "@orionis-framework/vite-plugin"
    record = data["packages"][f"node_modules/{plugin}"]
    if invalid == "other":
        frontend = Frontend.VUE if frontend != Frontend.VUE else Frontend.REACT
    elif invalid == "mixed":
        extension = "tsx" if frontend == Frontend.VUE else "vue"
        (root / f"resources/js/Pages/Home.{extension}").touch()
    elif invalid == "missing":
        (root / "vite.config.ts").unlink()
    elif invalid == "syntax":
        manifest.write_bytes(b"[]")
    elif invalid == "dependency":
        del package["dependencies"][frontend.value]
        manifest.write_text(json.dumps(package), encoding="utf-8")
    elif invalid == "hook":
        package["scripts"]["postinstall"] = "unexpected"
        manifest.write_text(json.dumps(package), encoding="utf-8")
    elif invalid == "redirect":
        record["resolved"] = "https://registry.npmjs.org/other/-/other-1.0.0.tgz"
    elif invalid == "missing_dev":
        del data["packages"]["node_modules/typescript"]
    elif invalid == "plugin":
        record["version"] = "0.4.0"
    elif invalid == "hash":
        record.pop("integrity")
    elif invalid == "local":
        record["resolved"] = "file:local.tgz"
    elif invalid == "link":
        record["link"] = True
    else:
        record["resolved"] = "https://registry.npmjs.org.example.com/plugin.tgz"
    lock.write_text(json.dumps(data), encoding="utf-8")
    original_manifest = manifest.read_bytes()
    original_lock = lock.read_bytes()
    with pytest.raises(CompatibilityError):
        validate_inertia_client(root, frontend)
    assert manifest.read_bytes() == original_manifest
    assert lock.read_bytes() == original_lock


@pytest.mark.smoke
@pytest.mark.parametrize("checkout", list(BRANCHES))
@pytest.mark.parametrize("all_drivers", [False, True])
def test_real_installation_and_sqlite_migrations(
    checkout: str,
    all_drivers: bool,
    tmp_path: Path,
    skeleton_roots: dict[str, Path],
) -> None:
    """
    Install each official stack and migrate only its disposable SQLite database.

    Parameters
    ----------
    checkout : str
        Official source branch to install through the complete workflow.
    all_drivers : bool
        Install every SDK and probe each concrete database and storage combination.
    tmp_path : Path
        Disposable parent containing the new application and its SQLite database.
    skeleton_roots : dict[str, Path]
        Read-only branch checkouts supplying the original environment templates.

    Returns
    -------
    None
        Check the installed application and verify that migrated tables contain no seed data.
    """
    if os.environ.get("ORIONIS_REAL_SMOKE") != "1":
        pytest.skip("Set ORIONIS_REAL_SMOKE=1 to allow real uv/network installation")
    stack = _stack(checkout)
    runner = Runner()
    prerequisites = check_prerequisites(runner, cwd=tmp_path)
    plan = InstallationPlan(
        name="smoke-example",
        path=tmp_path / "application",
        stack=stack,
        frontend=CLIENTS.get(checkout),
        storage=Storage.ALL if all_drivers else Storage.LOCAL,
        database=Database.ALL if all_drivers else Database.SQLITE,
    )
    result = Installer(plan, prerequisites, runner).install()
    run_post_install(
        result,
        PostInstallOptions(git=True, migrate=True),
        prerequisites,
        runner,
        UI(no_color=True),
        no_interaction=True,
    )
    assert result.creation == State.COMPLETED
    assert result.plan.source.branch == BRANCHES[checkout]
    if plan.frontend:
        for path in ("package.json", "package-lock.json", "vite.config.ts", "config/inertia.py"):
            assert (plan.path / path).read_text(encoding="utf-8") == (
                skeleton_roots[checkout] / path
            ).read_text(encoding="utf-8")
    expected_migrations = State.SKIPPED if stack == Stack.SLIM_REALTIME else State.COMPLETED
    assert result.migrations == expected_migrations, result.warnings
    assert result.git == State.COMPLETED
    assert result.exitCode == 0
    values = read_env(plan.path / ".env")
    assert values["APP_KEY"]
    assert not (plan.path / ".env.example").exists()
    assert (plan.path / ".env.reference").is_file()
    if stack != Stack.SLIM_REALTIME:
        database_path = plan.path / literal_value(values["DB_DATABASE"])
        assert database_path.is_file()
        with closing(sqlite3.connect(database_path.as_uri() + "?mode=ro", uri=True)) as database:
            tables = {
                row[0]
                for row in database.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'",
                )
            }
            assert "migrations" in tables
            if stack in {Stack.MASTER, Stack.SSR, Stack.INERTIA}:
                assert {
                    "users",
                    "permissions",
                    "roles",
                    "model_has_permissions",
                    "model_has_roles",
                    "role_has_permissions",
                    "personal_access_tokens",
                    "password_reset_tokens",
                }.issubset(tables)
                for table in ("users", "permissions", "roles"):
                    assert database.execute(f"SELECT COUNT(*) FROM {table}").fetchone() == (0,)
            if stack == Stack.SLIM_WORKER:
                assert "QUEUE_CONNECTION" not in values
                assert result.queue_connection == "database"
                assert {"jobs", "failed_jobs"}.issubset(tables)
    ignored = runner.run(
        [prerequisites.git, "check-ignore", "--no-index", ".env", ".venv/", "uv.lock"],
        cwd=plan.path,
    ).stdout.splitlines()
    assert set(ignored) == {".env", ".venv/"}
    revision = subprocess.run(
        [str(prerequisites.git), "rev-parse", "--is-inside-work-tree"],
        cwd=plan.path,
        capture_output=True,
        text=True,
        check=True,
    )
    assert revision.stdout.strip() == "true"
    if all_drivers:
        python = project_python(plan.path)
        for storage in Storage:
            if storage == Storage.ALL:
                continue
            for database in Database:
                if database == Database.ALL:
                    continue
                selected = InstallationPlan(
                    name=plan.name,
                    path=plan.path,
                    stack=stack,
                    frontend=CLIENTS.get(checkout),
                    storage=Storage.ALL,
                    database=Database.ALL,
                    default_storage=storage,
                    default_database=database,
                )
                for name in (".env.example", "env.example"):
                    if (skeleton_roots[checkout] / name).is_file():
                        shutil.copyfile(skeleton_roots[checkout] / name, plan.path / name)
                configure_environment(plan.path, selected)
                assert not (plan.path / ".env.example").exists()
                verify_configuration(probe_json(runner, python, plan.path, CONFIG_PROBE), selected)


@pytest.mark.parametrize(
    "storage,database",
    [
        (Storage.LOCAL, Database.SQLITE),
        (Storage.S3, Database.ORACLE),
    ],
)
def test_minimal_mcp_configuration(
    tmp_path: Path,
    storage: Storage,
    database: Database,
) -> None:
    """
    Configure Slim MCP without distributed database or filesystem overrides.

    Parameters
    ----------
    tmp_path : Path
        Minimal MCP staging directory matching the official branch structure.
    storage : Storage
        Selected filesystem driver.
    database : Database
        Selected database connection.

    Returns
    -------
    None
        Check the generated connection fields for the selected database and storage.
    """
    for name in (
        "pyproject.toml",
        "reactor",
        "bootstrap/app.py",
        "config/app.py",
        "config/mcp.py",
        ".gitignore",
    ):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
    (tmp_path / ".env.example").write_text(
        "APP_NAME=Orionis\nAPP_KEY=\nFILESYSTEM_DISK=local\n"
        "DB_CONNECTION=sqlite\nDB_DATABASE=database/database.sqlite\n",
        encoding="utf-8",
    )
    plan = InstallationPlan(
        name="mcp-example",
        path=tmp_path,
        stack=Stack.SLIM_MCP,
        storage=storage,
        database=database,
    )

    validate_tree(tmp_path)
    configure_environment(tmp_path, plan)
    ensure_gitignore(tmp_path)

    values = read_env(tmp_path / ".env")
    assert values["APP_NAME"] == plan.name
    assert values["FILESYSTEM_DISK"] == storage.value
    assert values["DB_CONNECTION"] == database.value
    assert values["CORS_ALLOW_ORIGINS"] == "list:[]"
    if database == Database.SQLITE:
        assert (tmp_path / literal_value(values["DB_DATABASE"])).parent == tmp_path / "database"
        assert (tmp_path / "database").is_dir()
    else:
        assert literal_value(values["DB_SERVICE_NAME"]) == "configure-me"
        assert "DB_DATABASE" not in values
    assert not (tmp_path / "config/database.py").exists()
    assert not (tmp_path / "config/filesystems.py").exists()


@pytest.mark.parametrize("filename", ["database.py", "filesystems.py"])
@pytest.mark.parametrize("source", ["default = (", 'default = "unsupported"'])
def test_existing_mcp_driver_overrides_are_validated(
    tmp_path: Path,
    filename: str,
    source: str,
) -> None:
    """
    Reject broken explicit overrides instead of silently inheriting defaults.

    Parameters
    ----------
    tmp_path : Path
        Isolated application with one invalid configuration override.
    filename : str
        Optional database or filesystem override to validate.
    source : str
        Invalid syntax or configuration missing the selected driver contract.

    Returns
    -------
    None
        Check that an incompatible override triggers a compatibility error.
    """
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / filename).write_text(source, encoding="utf-8")
    plan = InstallationPlan(name="mcp-example", path=tmp_path, stack=Stack.SLIM_MCP)

    with pytest.raises(CompatibilityError):
        config_contract(tmp_path, plan)
