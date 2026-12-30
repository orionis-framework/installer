"""
Verify the three official Inertia branches in disposable applications.
"""

import argparse
import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from orionis_installer.configuration import (
    configure_environment,
    configure_pyproject,
    ensure_gitignore,
    read_env,
)
from orionis_installer.models import Frontend, InstallationPlan, Stack
from orionis_installer.processes import isolated_environment
from orionis_installer.skeleton import validate_inertia_client, validate_tree


# Run inside the isolated interpreter, without importing the installer or framework checkout.
CHECK_PAGE = """
import asyncio
import sys
from pathlib import Path

import orionis
from bootstrap.app import app

assert Path(orionis.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())

async def request(path):
    messages = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    await app(
        {
            "type": "http", "method": "GET", "path": path, "scheme": "http",
            "http_version": "1.1", "server": ("127.0.0.1", 8000),
            "client": ("127.0.0.1", 51234), "query_string": b"",
            "headers": [(b"host", b"127.0.0.1:8000")],
        },
        receive, send,
    )
    return messages[0], b"".join(frame.get("body", b"") for frame in messages)

async def check():
    try:
        for path, component in (("/", b'"Welcome"'), ("/login", b'"Login"')):
            start, body = await request(path)
            assert start["status"] == 200, (path, start["status"])
            assert b'<html lang=' in body
            assert body.count(b'data-page="app"') == 1 and component in body
            assert body.count(b'id="app"') == 1 and b'<!--orionis:inertia-' not in body
            assert b"/build/assets/" in body and b"/@vite/client" not in body
        start, _ = await request("/profile")
        assert start["status"] in (302, 303)
        assert dict(start["headers"])[b"location"].endswith(b"/login")
    finally:
        await app.aclose()

asyncio.run(check())
"""

CHECK_VITE = """
import { createServer, resolveConfig } from 'vite'
import { readFile, access } from 'node:fs/promises'
import { resolve } from 'node:path'
import { strict as assert } from 'node:assert'

const entry = process.argv[1]
const manifest = JSON.parse(await readFile('storage/inertia/client/manifest.json', 'utf8'))
assert.equal(manifest[entry].isEntry, true)
await access(resolve('storage/app/public/build', manifest[entry].file))
await assert.rejects(access('public'), { code: 'ENOENT' })
await assert.rejects(access('storage/app/public/build/.vite/manifest.json'), { code: 'ENOENT' })
await access('storage/inertia/ssr/server.mjs')
const marker = 'storage/framework/vite.hot'
await assert.rejects(access(marker), { code: 'ENOENT' })
const server = await createServer({ server: { port: 0 }, logLevel: 'error' })
try {
    await server.listen()
    const hot = JSON.parse(await readFile(marker, 'utf8'))
    const origin = 'http://127.0.0.1:' + server.httpServer.address().port
    assert.equal(hot.schema, 1)
    assert.equal(hot.baseUrl, origin + '/')
    assert.deepEqual(hot.entries, [entry])
    assert.ok(hot.instance)
    assert.equal((await fetch(origin + '/__inertia_ssr', { method: 'POST' })).status, 404)
    for (const path of ['/@vite/client', '/' + entry]) {
        const result = await fetch(origin + path, { headers: { Origin: 'http://127.0.0.1:8000' } })
        assert.equal(result.status, 200)
        assert.equal(result.headers.get('access-control-allow-origin'), 'http://127.0.0.1:8000')
    }
} finally {
    await server.close()
}
await assert.rejects(access(marker), { code: 'ENOENT' })
for (const ssr of [false, true]) {
    // Resolve plugin hooks as Vite does when running the two build scripts.
    const config = await resolveConfig({
        build: { ssr: ssr ? entry : false }, logLevel: 'error',
    }, 'build', 'production')
    assert.equal(config.appType, 'custom')
    assert.equal(config.base, '/build/')
    const output = ssr ? 'storage/inertia/ssr' : 'storage/app/public/build'
    assert.equal(resolve(config.build.outDir), resolve(output))
    assert.equal(config.build.manifest, false)
    assert.equal(resolve(config.build.rolldownOptions.input), resolve(entry))
    assert.equal(config.build.sourcemap, false)
}
"""


def copy_template(template: Path, staging: Path) -> None:
    """
    Copy a trusted clean checkout or export without repository or local runtime data.

    Parameters
    ----------
    template : Path
        Root of a trusted Inertia checkout.
    staging : Path
        Temporary application directory used for frontend checks.

    Returns
    -------
    None
        Populate the disposable application without local dependencies.

    Raises
    ------
    ValueError
        If the checkout contains unexpected local npm files.
    """
    validate_tree(template)
    if (template / "vendor/npm").exists():
        raise ValueError(f"Unexpected local npm files in {template.name}")
    shutil.copytree(template, staging, symlinks=True, ignore=shutil.ignore_patterns(".git"))
    validate_tree(staging)


def check_plugin(staging: Path, integrity: str) -> None:
    """
    Require the official npm URL and the exact release bytes locked by the branch.

    Parameters
    ----------
    staging : Path
        Temporary application directory used for frontend checks.
    integrity : str
        Expected npm integrity string for the verified Vite plugin tarball.

    Returns
    -------
    None
        Accept the matching registry URL and integrity value.

    Raises
    ------
    ValueError
        If the locked plugin source or integrity differs from the release.
    """
    lock = json.loads((staging / "package-lock.json").read_bytes())
    plugin = lock["packages"]["node_modules/@orionis-framework/vite-plugin"]
    url = "https://registry.npmjs.org/@orionis-framework/vite-plugin/-/vite-plugin-1.0.0.tgz"
    if plugin["integrity"] != integrity or plugin["resolved"] != url:
        raise ValueError(f"Vite plugin mismatch in {staging.name}/package-lock.json")


def prepare_client(template: Path, staging: Path, frontend: Frontend) -> str:
    """
    Configure a disposable client and validate its documented browser entry.

    Parameters
    ----------
    template : Path
        Trusted Inertia template checkout.
    staging : Path
        Temporary project directory for the selected frontend.
    frontend : Frontend
        Adapter provided by the branch under test.

    Returns
    -------
    str
        Expected Vite browser entry relative to the project directory.
    """
    plan = InstallationPlan("workspace", staging, stack=Stack.INERTIA, frontend=frontend)
    copy_template(template, staging)
    validate_inertia_client(staging, frontend)
    assert not (staging / "clients").exists()
    assert not (staging / "resources/vite.mjs").exists()
    assert not (staging / "resources/vite").exists()
    assert (staging / "resources/views/app.html").is_file()
    assert (staging / "vite.config.ts").is_file()
    if frontend != Frontend.VUE:
        assert not list((staging / "resources/js").rglob("*.vue"))
    configure_pyproject(staging, plan)
    configure_environment(staging, plan)
    ensure_gitignore(staging)
    validate_tree(staging, configured=True)
    settings = read_env(staging / ".env")
    assert "INERTIA_DEV_ORIGIN" not in settings
    assert "INERTIA_ENTRY" not in settings
    entry = "resources/js/app.tsx" if frontend == Frontend.REACT else "resources/js/app.ts"
    reference = (staging / ".env.reference").read_text(encoding="utf-8")
    assert f'# INERTIA_ENTRY="{entry}"' in reference.splitlines()
    return entry


def check_application(staging: Path, python: Path) -> None:
    """
    Verify migrations and account pages with the temporary project's SQLite database.

    Parameters
    ----------
    staging : Path
        Generated application with compiled browser and renderer assets.
    python : Path
        Interpreter of the isolated framework installation.

    Returns
    -------
    None
        Complete the schema and application checks in the temporary environment.
    """
    env = isolated_environment(cwd=staging)
    for command in (["migrate"], ["auth:migrate"], ["tests", "--no-panel"]):
        subprocess.run([python, "reactor", *command], cwd=staging, env=env, check=True, timeout=300)
    dotenv = staging / ".env"
    production = [
        line
        for line in dotenv.read_text(encoding="utf-8").splitlines()
        if not line.startswith(("APP_DEBUG=", "APP_ENV="))
    ]
    production.extend(("APP_DEBUG=False", "APP_ENV=production"))
    dotenv.write_text("\n".join(production) + "\n", encoding="utf-8")
    subprocess.run([python, "-c", CHECK_PAGE], cwd=staging, env=env, check=True, timeout=180)


def _build_client(staging: Path, npm: str, node: str, env: dict[str, str], entry: str) -> None:
    """
    Build the client and SSR bundles and exercise the Vite development server.

    Parameters
    ----------
    staging : Path
        Temporary checkout for a single frontend.
    npm : str
        Absolute path to the npm launcher.
    node : str
        Absolute path to the Node.js runtime.
    env : dict[str, str]
        Isolated package manager and process environment.
    entry : str
        Relative TypeScript entry to check in the Vite manifest.

    Returns
    -------
    None
        Verify the generated bundles and development server lifecycle.

    Raises
    ------
    subprocess.CalledProcessError
        If a build, type check or Vite probe exits unsuccessfully.
    subprocess.TimeoutExpired
        If a build or probe exceeds its time limit.
    """
    for command in (
        ["ci", "--ignore-scripts", "--no-audit", "--no-fund"],
        ["run", "check"],
        ["run", "build"],
        ["run", "build:ssr"],
    ):
        subprocess.run(
            [npm, *command],
            cwd=staging,
            env=env,
            check=True,
            timeout=900 if command[0] == "ci" else 300,
        )
    subprocess.run(
        [node, "--input-type=module", "-e", CHECK_VITE, entry],
        cwd=staging,
        env=env,
        check=True,
        timeout=180,
    )


def verify_preview(
    template: Path, npm: str, node: str, wheel: Path | None, archive: Path | None
) -> None:
    """
    Build the three clients and check production documents and guest redirects.

    Parameters
    ----------
    template : Path
        Directory containing the three official Inertia checkouts.
    npm : str
        Resolved npm executable.
    node : str
        Resolved Node.js executable.
    wheel : Path or None
        Framework wheel for isolated application checks.
    archive : Path or None
        Plugin tarball to verify against each generated lockfile.

    Returns
    -------
    None
        Finish verification of the browser and server builds for each adapter.
    """
    env = isolated_environment(cwd=Path.cwd(), excluded_roots=(template,))
    with TemporaryDirectory(prefix="orionis preview ") as tmp:
        root = Path(tmp)
        venv = root / "env"
        python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        env["npm_config_cache"] = str(root / "npm-cache")
        env["npm_config_userconfig"] = str(root / ".npmrc")
        env["npm_config_registry"] = "https://registry.npmjs.org/"
        env["npm_config_ignore_scripts"] = "true"
        if wheel:
            subprocess.run(
                ["uv", "venv", "--python", sys.executable, venv], cwd=root, check=True, env=env
            )
            subprocess.run(
                ["uv", "pip", "install", "--python", python, wheel], cwd=root, check=True, env=env
            )
            env["VIRTUAL_ENV"] = str(venv)
        if archive:
            with archive.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha512").digest()
            integrity = "sha512-" + base64.b64encode(digest).decode("ascii")
            env["npm_config_prefer_offline"] = "true"
        checkouts = {
            Frontend.VUE: "inertia",
            Frontend.REACT: "inertia_react",
            Frontend.SVELTE: "inertia_svelte",
        }
        for frontend, directory in checkouts.items():
            staging = root / frontend.value
            entry = prepare_client(template / directory, staging, frontend)
            # The Vite plugin resolves the application's public disk through Reactor.
            if not wheel:
                subprocess.run(
                    ["uv", "sync", "--no-dev"], cwd=staging, env=env, check=True, timeout=900
                )
            if archive:
                check_plugin(staging, integrity)
                if frontend == Frontend.VUE:
                    subprocess.run(
                        [npm, "cache", "add", archive, "--ignore-scripts"],
                        cwd=root,
                        env=env,
                        check=True,
                        timeout=120,
                    )
            _build_client(staging, npm, node, env, entry)
            interpreter = python if wheel else staging / ".venv" / python.relative_to(venv)
            check_application(staging, interpreter)
            print(f"{frontend.value}: client, renderer and production document verified")


def main() -> None:
    """
    Validate local release inputs before running the Inertia preview.

    Returns
    -------
    None
        Complete the selected checks or propagate a validation failure.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "template", type=Path, help="directory containing inertia, inertia_react and inertia_svelte"
    )
    parser.add_argument("wheel", nargs="?", type=Path, help="optional trusted Orionis wheel")
    parser.add_argument(
        "--plugin-tarball",
        type=Path,
        help="official Vite plugin release for the isolated npm cache",
    )
    args = parser.parse_args()
    wheel = args.wheel.resolve(strict=True) if args.wheel else None
    archive = args.plugin_tarball.resolve(strict=True) if args.plugin_tarball else None
    template = args.template.resolve(strict=True)
    npm = shutil.which("npm")
    node = shutil.which("node")
    if not node or not npm:
        parser.error("Install Node.js and npm")
    if wheel and (not wheel.name.startswith("orionis-") or wheel.suffix != ".whl"):
        parser.error("Provide an Orionis wheel")
    if archive and (not archive.is_file() or archive.suffix != ".tgz"):
        parser.error("Provide the official Vite plugin release tarball")
    verify_preview(template, npm, node, wheel, archive)


if __name__ == "__main__":
    main()
