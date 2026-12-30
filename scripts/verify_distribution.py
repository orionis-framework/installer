"""
Verify the built wheel in isolated environments across all official templates.
"""

import json
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from zipfile import ZipFile
from orionis_installer import __version__
from orionis_installer.configuration import literal_value, read_env
from orionis_installer.installer import project_python
from orionis_installer.messages import MESSAGES
from orionis_installer.models import Frontend, InstallationPlan, Stack
from orionis_installer.prerequisites import Prerequisites, check_prerequisites
from orionis_installer.processes import Runner, isolated_environment, resolve_executable


LOCKFILE = "uv.lock"

APPLICATION_PROBE = """import asyncio, json, sys
from importlib.metadata import version
from bootstrap.app import app
from faker import Faker
from orionis.encrypter.contracts.encrypter import IEncrypter
import orionis

async def check():
    await app.boot()
    try:
        assert Faker().name()
        crypt = await app.make(IEncrypter)
        assert crypt.decrypt(crypt.encrypt("installer-check")) == "installer-check"
        assert app.config("database.default") == "sqlite"
        assert app.config("filesystems.default") == "local"
        return app.config("app.name")
    finally:
        await app.aclose()

name = asyncio.run(check())
print(json.dumps({"python": sys.version.split()[0], "orionis": version("orionis"),
                  "name": name, "prefix": sys.prefix, "package": orionis.__file__}))
"""


def main() -> None:
    """
    Verify wheel isolation and create every official stack through uvx.

    Returns
    -------
    None
        Check the installed entry point, application runtime, and schema migrations.

    Raises
    ------
    AssertionError
        If distribution contents or application behavior violate the contract.
    """
    checkout = Path(__file__).resolve().parents[1]
    wheel = checkout / "dist" / f"orionis_installer-{__version__}-py3-none-any.whl"
    assert wheel.is_file(), "Build the distribution first with uv build."
    # Each source branch owns its frontend. A stale overlay must never ship.
    with ZipFile(wheel) as archive:
        assert not any(
            name.startswith("orionis_installer/templates/") for name in archive.namelist()
        )
        assert "orionis_installer/py.typed" in archive.namelist()
    # uv run prepends the checkout's .venv to PATH when launching this verifier.
    runner = Runner(environ=isolated_environment(cwd=checkout, excluded_roots=(checkout,)))
    prerequisites = check_prerequisites(runner, cwd=checkout)
    uvx = resolve_executable("uvx", checkout, excluded_roots=(checkout,))
    assert uvx is not None, "A real uvx launcher is required for this verification."
    with tempfile.TemporaryDirectory(prefix="orionis-wheel-verification-") as temporary:
        root = Path(temporary)
        environment = root / "clean wheel environment"
        runner.run([prerequisites.uv, "venv", "--python", "3.14", environment], cwd=root)
        scripts = environment / ("Scripts" if os.name == "nt" else "bin")
        python = scripts / ("python.exe" if os.name == "nt" else "python")
        entry = scripts / ("orionis.exe" if os.name == "nt" else "orionis")
        runner.run([prerequisites.uv, "pip", "install", "--python", python, wheel], cwd=root)
        for arguments in (["--version"], ["--help"], ["new", "--help"]):
            response = runner.run([entry, *arguments], cwd=root)
            assert response.stdout.strip()
        response = runner.run(
            [
                python,
                "-I",
                "-c",
                "import json,importlib.metadata as m,orionis_installer as i; "
                "print(json.dumps({'file':i.__file__,'packages':[d.metadata['Name'] "
                "for d in m.distributions()]}))",
            ],
            cwd=root,
        )
        data = json.loads(response.stdout)
        assert Path(data["file"]).is_relative_to(environment)
        forbidden = {"orionis", "faker", "boto3", "oracledb", "redshift-connector"}
        assert not forbidden & {name.lower() for name in data["packages"]}
        print(
            "Clean wheel: entry point, help, version and installer-only dependencies verified.",
            flush=True,
        )
        version = runner.run(
            [uvx, "--python", "3.14", "--from", wheel, "orionis", "--version"], cwd=root
        )
        assert f"orionis-installer {__version__}" in version.stdout
        keys = set()
        variants: list[tuple[Stack, Frontend | None]] = [
            (stack, None) for stack in Stack if stack != Stack.INERTIA
        ]
        variants.extend((Stack.INERTIA, frontend) for frontend in Frontend)
        for stack, frontend in variants:
            with tempfile.TemporaryDirectory(dir=root) as directory:
                key = verify_application(
                    Path(directory), stack, frontend, wheel, uvx, prerequisites, runner
                )
                assert key not in keys, "Each fresh application must generate its own key."
                keys.add(key)
        assert len(keys) == 10, "The release must verify ten distinct installations."


def verify_application(
    root: Path,
    stack: Stack,
    frontend: Frontend | None,
    wheel: Path,
    uvx: Path,
    prerequisites: Prerequisites,
    runner: Runner,
) -> str:
    """
    Create one stack from the wheel and exercise its project-local runtime.

    Parameters
    ----------
    root : Path
        Disposable parent directory.
    stack : Stack
        Official skeleton to install.
    frontend : Frontend or None
        Official Inertia client, omitted for all other stacks.
    wheel : Path
        Built installer distribution.
    uvx : Path
        uv tool launcher.
    prerequisites : Prerequisites
        Resolved Git and uv executables.
    runner : Runner
        Isolated subprocess runner.

    Returns
    -------
    str
        Generated application key used only to check uniqueness within this run.
    """
    name = f"wheel-{stack.value.replace('_', '-')}"
    if frontend:
        name += f"-{frontend.value}"
    project = root / f"{name} with spaces ñ &"
    plan = InstallationPlan(name, project, stack=stack, frontend=frontend)
    response = runner.run(
        [
            uvx,
            "--python",
            "3.14",
            "--from",
            wheel,
            "orionis",
            "new",
            name,
            "--stack",
            stack.value,
            *(["--frontend", frontend.value] if frontend else []),
            "--path",
            project,
            "--no-interaction",
            "--no-color",
            "--git",
            "--migrate",
        ],
        cwd=root,
        timeout=900,
        check=False,
    )
    assert response.returncode == 0, f"{name}: uvx failed with status {response.returncode}"
    assert (project / ".git").is_dir() and (project / LOCKFILE).is_file()
    assert not runner.run([prerequisites.git, "remote"], cwd=project).stdout.strip()
    assert not runner.run([prerequisites.git, "ls-files", ".env"], cwd=project).stdout.strip()
    application_environment = read_env(project / ".env")
    expected_keys = {"APP_NAME", "APP_KEY", "DB_CONNECTION", "DB_DATABASE", "FILESYSTEM_DISK"}
    if (project / "config" / "mcp.py").is_file():
        expected_keys.add("CORS_ALLOW_ORIGINS")
        assert application_environment["CORS_ALLOW_ORIGINS"] == "list:[]"
    assert application_environment.keys() == expected_keys
    key = application_environment["APP_KEY"]
    assert key and key not in response.stdout and key not in response.stderr
    assert application_environment["APP_NAME"] == name
    assert application_environment["DB_CONNECTION"] == "sqlite"
    assert application_environment["FILESYSTEM_DISK"] == "local"
    assert not (project / ".env.example").exists()
    assert not (project / "env.example").exists()
    assert (project / ".env.reference").is_file()
    assert not (project / ".orionis-install.json").exists()
    source = plan.source
    if frontend:
        package = json.loads((project / "package.json").read_bytes())
        adapter = "vue3" if frontend == Frontend.VUE else frontend.value
        assert f"@inertiajs/{adapter}" in package["dependencies"]
        assert package["devDependencies"]["@orionis-framework/vite-plugin"] == "1.0.0"
        assert not (project / "node_modules").exists()
        assert not (project / "vendor/npm").exists()
        entry = "resources/js/app.tsx" if frontend == Frontend.REACT else "resources/js/app.ts"
        assert (project / entry).is_file()
        assert f'# INERTIA_ENTRY="{entry}"' in (project / ".env.reference").read_text("utf-8")

    clone_message = MESSAGES["phase_clone"].format(
        stack=source.label, repository=source.repository, branch=source.branch
    )
    assert "".join(clone_message.split()) in "".join(response.stdout.split())
    database = project / Path(literal_value(application_environment["DB_DATABASE"]))
    if stack in (Stack.MASTER, Stack.SSR, Stack.INERTIA):
        assert database.is_relative_to(project) and database.is_file()
        with closing(sqlite3.connect(database)) as connection:
            tables = {
                table
                for (table,) in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            assert connection.execute("SELECT COUNT(*) FROM users").fetchone() == (0,)
            assert connection.execute("SELECT COUNT(*) FROM migrations").fetchone()[0] >= 1
        assert {
            "migrations",
            "users",
            "permissions",
            "roles",
            "personal_access_tokens",
            "password_reset_tokens",
        } <= tables

    python = project_python(project)
    child = runner.run([python, "-B", "-c", APPLICATION_PROBE], cwd=project)
    runtime = json.loads(child.stdout.splitlines()[-1])
    assert runtime["name"] == name
    assert Path(runtime["prefix"]) == project / ".venv"
    assert Path(runtime["package"]).is_relative_to(project / ".venv")
    assert runtime["python"].startswith("3.14.")
    runner.run([prerequisites.uv, "lock", "--check"], cwd=project)
    for command in ((prerequisites.uv, "run", "--no-sync", "orionis"), (python, "reactor")):
        tests = runner.run([*command, "tests"], cwd=project)
        assert "PASSED" in tests.stdout, f"{name}: {command[-1]} ran no sample tests"
    ignored = runner.run(
        [prerequisites.git, "check-ignore", "--no-index", ".env", ".venv/", LOCKFILE],
        cwd=project,
    ).stdout.splitlines()
    assert ".env" in ignored and ".venv/" in ignored and LOCKFILE not in ignored
    print(
        f"{name}: Python {runtime['python']}, Orionis {runtime['orionis']}; "
        "verified venv, dotenv, key, lockfile, migrations and tests via both app entry points.",
        flush=True,
    )
    return key


if __name__ == "__main__":
    main()
