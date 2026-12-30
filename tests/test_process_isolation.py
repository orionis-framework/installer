"""
Exercise process isolation with synthetic credentials and offline tool invocations.
"""

import json
import os
import sys
from pathlib import Path
import pytest
from orionis_installer.processes import Runner, isolated_environment, resolve_executable

PROXY = {
    "HTTPS_PROXY": "https://user:proxy-test@example.invalid",
    "http_proxy": "http://user:proxy-test@example.invalid",
    "ALL_PROXY": "http://user:proxy-test@example.invalid",
    "NO_PROXY": "internal.example.invalid",
}
UV_SETTINGS = {
    "UV_INDEX_URL": "https://user:index-test@example.invalid/simple/",
    "UV_INDEX_PRIVATE_USERNAME": "private",
    "UV_INDEX_PRIVATE_PASSWORD": "index-test",
    "UV_DEFAULT_INDEX": "https://user:index-test@example.invalid/simple/",
    "UV_OFFLINE": "1",
    "UV_PYTHON_DOWNLOADS": "never",
    "UV_PYTHON_INSTALL_MIRROR": "https://user:mirror-test@example.invalid/",
}
UNTRUSTED = {
    "GIT_SSL_NO_VERIFY": "1",
    "GIT_DIR": "unexpected",
    "GIT_ASKPASS": "unexpected",
    "UV_CONFIG_FILE": "unexpected",
    "UV_INSECURE_HOST": "*",
    "UV_PUBLISH_TOKEN": "publish-test",
    "PYTHONPATH": "unexpected",
    "APP_KEY": "app-test",
}


@pytest.mark.parametrize("name", [None, "python", "uvx", "uv.com.exe", "git-helper", "git.cmd"])
def test_unknown_tools_and_applications_receive_no_credentials(
    tmp_path: Path, name: str | None
) -> None:
    """
    Keep credentials private by default, including for similarly named tools.

    Parameters
    ----------
    tmp_path : Path
        Working directory used to resolve the simulated executable.
    name : str or None
        Executable name, or None when the process has no known identity.

    Returns
    -------
    None
        Check that inherited secrets stay out of each unrecognized process environment.
    """
    inherited = PROXY | UV_SETTINGS | UNTRUSTED
    executable = tmp_path / name if name else None
    child = isolated_environment(inherited, cwd=tmp_path, executable=executable)
    assert {key.upper() for key in child}.isdisjoint(key.upper() for key in inherited)
    assert isolated_environment(inherited, cwd=tmp_path, executable=Path("uv")) == child


@pytest.mark.parametrize("tool", ["git", "uv"])
def test_credentials_are_scoped_to_the_download_tool(tmp_path: Path, tool: str) -> None:
    """
    Preserve private index and proxy support for the exact programs that need them.

    Parameters
    ----------
    tmp_path : Path
        Directory used to construct the absolute executable path.
    tool : str
        Download tool receiving the filtered environment.

    Returns
    -------
    None
        Compare each tool environment with the proxy and index settings it requires.
    """
    inherited = PROXY | UV_SETTINGS | UNTRUSTED | {"UV_NO_CONFIG": "0"}
    executable = tmp_path / (tool.upper() + ".EXE" if os.name == "nt" else tool)
    child = isolated_environment(inherited, cwd=tmp_path, executable=executable)
    assert child.keys().isdisjoint(UNTRUSTED)
    for key, value in PROXY.items():
        assert child[key.upper() if os.name == "nt" else key] == value
    if tool == "uv":
        assert UV_SETTINGS.items() <= child.items()
        assert child["UV_NO_CONFIG"] == "1"
    else:
        assert not any(key.startswith("UV_") for key in child)


def test_real_application_process_preserves_only_explicit_overrides(tmp_path: Path) -> None:
    """
    Inspect environment names in a real interpreter without printing any secret values.

    Parameters
    ----------
    tmp_path : Path
        Working directory for the isolated Python process.

    Returns
    -------
    None
        Check the child environment keys and preserve the parent settings.
    """
    inherited = PROXY | UV_SETTINGS | UNTRUSTED | {"uv_index_canary_password": "synthetic"}
    runner = Runner(environ=inherited)
    result = runner.run(
        [sys.executable, "-I", "-c", "import json,os; print(json.dumps(sorted(os.environ)))"],
        cwd=tmp_path,
        env={"EXPLICIT_MARKER": "ok"},
    )
    keys = {key.upper() for key in json.loads(result.stdout)}
    assert "EXPLICIT_MARKER" in keys
    assert keys.isdisjoint(key.upper() for key in inherited)
    assert runner.environ == inherited


def test_git_policy_rejects_inherited_overrides(tmp_path: Path) -> None:
    """
    Enforce HTTPS, certificate and object verification even with ambient overrides.

    Parameters
    ----------
    tmp_path : Path
        Working directory used to build the Git environment.

    Returns
    -------
    None
        Check the effective Git transport, redirect and object validation settings.
    """
    child = isolated_environment(
        UNTRUSTED
        | {
            "GIT_ALLOW_PROTOCOL": "file",
            "GIT_CONFIG_GLOBAL": "unexpected",
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "http.sslVerify",
            "GIT_CONFIG_VALUE_0": "false",
        },
        cwd=tmp_path,
        executable=tmp_path / "git",
    )
    assert child["GIT_ALLOW_PROTOCOL"] == "https"
    assert child["GIT_CONFIG_GLOBAL"] == os.devnull
    assert child["GIT_CONFIG_NOSYSTEM"] == "1"
    options = {
        child[f"GIT_CONFIG_KEY_{i}"]: child[f"GIT_CONFIG_VALUE_{i}"]
        for i in range(int(child["GIT_CONFIG_COUNT"]))
    }
    assert options["core.hooksPath"] == os.devnull
    assert options["init.templateDir"] == ""
    assert options["http.sslVerify"] == "true"
    assert options["http.followRedirects"] == "false"
    assert options["fetch.fsckObjects"] == "true"


def test_real_git_blocks_local_repository_transport(tmp_path: Path) -> None:
    """
    Confirm Git initialization works while local clones are disabled.

    Parameters
    ----------
    tmp_path : Path
        Parent of the local repository and proposed clone.

    Returns
    -------
    None
        Check that Git rejects the local clone request.
    """
    git = resolve_executable("git", tmp_path)
    if git is None:
        pytest.skip("Git unavailable")
    runner = Runner()
    runner.run([git, "init", "--bare", "origin.git"], cwd=tmp_path)
    result = runner.run(
        [git, "ls-remote", (tmp_path / "origin.git").as_uri()], cwd=tmp_path, check=False
    )
    assert result.returncode != 0


def test_real_uv_ignores_external_configuration(tmp_path: Path) -> None:
    """
    Lock a dependency-free project offline alongside an invalid uv configuration.

    Parameters
    ----------
    tmp_path : Path
        Directory for the isolated project and test configuration.

    Returns
    -------
    None
        Check that the offline operation creates the project lock file.
    """
    uv = resolve_executable("uv", tmp_path)
    if uv is None:
        pytest.skip("uv unavailable")
    (tmp_path / "uv.toml").write_text("invalid = [\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname="test-app"\nversion="1.0"\nrequires-python=">=3.14"\n',
        encoding="utf-8",
    )
    runner = Runner()
    runner.run([uv, "lock", "--offline", "--python", sys.executable], cwd=tmp_path)
    assert (tmp_path / "uv.lock").is_file()
