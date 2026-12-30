<p align="center">
  <a href="https://orionis-framework.com/">
    <img src="https://raw.githubusercontent.com/orionis-framework/.github/main/profile/assets/orionis.jpg" width="100%" alt="Orionis Framework — Cosmo reaches for a shooting star" />
  </a>
</p>

<p align="center">
  <strong>Orionis Installer</strong><br />
  Choose one of ten Python application templates and review your project in a full-screen terminal.
</p>

<p align="center">
  <a href="#installation"><strong>Get started</strong></a> &nbsp;&nbsp;
  <a href="#templates"><strong>Templates</strong></a> &nbsp;&nbsp;
  <a href="#vue-react-and-svelte-with-inertia"><strong>Inertia</strong></a> &nbsp;&nbsp;
  <a href="#command-line-options"><strong>Options</strong></a> &nbsp;&nbsp;
  <a href="https://docs.orionis-framework.com/en/getting-started/installation/"><strong>Documentation</strong></a> &nbsp;&nbsp;
  <a href="https://docs.orionis-framework.com/es/getting-started/installation/"><strong>En español</strong></a> &nbsp;&nbsp;
  <a href="https://github.com/orionis-framework/framework"><strong>Framework</strong></a>
</p>

<p align="center">
  <a href="https://pypi.org/project/orionis-installer/"><img src="https://img.shields.io/pypi/v/orionis-installer?label=PyPI&amp;style=flat-square&amp;labelColor=152746&amp;color=007b91" alt="Latest Orionis Installer release on PyPI" /></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/Python-3.14-26659a?style=flat-square&amp;labelColor=152746&amp;logo=python&amp;logoColor=white" alt="Python 3.14 projects" /></a>
  <a href="https://github.com/orionis-framework/installer/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/orionis-framework/installer/ci.yml?branch=master&amp;label=Tests&amp;style=flat-square&amp;labelColor=152746" alt="Test suite on master" /></a>
  <a href="https://github.com/orionis-framework/installer/blob/master/LICENCE"><img src="https://img.shields.io/badge/License-MIT-ffce54?style=flat-square&amp;labelColor=152746" alt="MIT license" /></a>
</p>

<a id="create-a-project"></a>

## Installation

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and [Git](https://git-scm.com/install/). From the directory where you keep your projects, start **Orionis Installer 1.4.0** from [PyPI](https://pypi.org/project/orionis-installer/1.4.0/).

```bash
uvx --python 3.14 --from orionis-installer==1.4.0 orionis new
```

Choose a template, name your project and select its storage and database. The defaults are **Blank**, local storage and SQLite. Review the destination, source branch and drivers before you confirm.

<p align="center">
  <img src="https://raw.githubusercontent.com/orionis-framework/installer/master/.github/assets/installer.svg" width="100%" alt="Full-screen installer showing the template catalog, Inertia preview and keyboard controls" />
</p>

| Key | Action |
| :--- | :--- |
| **↑** / **↓** or a number | Preview a template or driver. Press **Enter** to select it. |
| **Enter** | Keep a suggested value or accept your edit. Start typing to replace a suggestion. |
| **Esc** | Return to an earlier answer before creating the project. |
| **Page Up** / **Page Down** | Read the rest of a long installation plan or result. |
| **Ctrl+C** | Cancel the installation. |

The installer creates a Python 3.14 environment in `.venv`, locks dependencies in `uv.lock` and verifies the application. You can then initialize Git and run migrations. Press **Enter** on the result screen to return to your shell with the next commands still visible.

## Your first API

To keep the `orionis new` command available, install the tool once with uv. The examples below use this installation.

```bash
uv tool install --python 3.14 orionis-installer==1.4.0
orionis --version
```

Run `uv tool update-shell` and reopen the terminal if uv's tools directory is missing from your `PATH`.

Create a Slim API without prompts, then start its development server.

```bash
orionis new my-api --stack slim_api --no-interaction
cd my-api
uv run orionis serve
```

Open `http://127.0.0.1:8000/api/example` and check that the JSON response reports `"status": "healthy"`. Press **Ctrl+C** to stop the server.

Use `orionis new` in a parent directory to create another project. Inside an application, use `uv run orionis` to run its own [Reactor commands](#run-your-project).

## Templates

Each template lives on a separate branch of the [Orionis skeleton repository](https://github.com/orionis-framework/skeleton). Choose **Inertia** in the installer to see the three frontend options.

| Application | Arguments after `orionis new NAME` | Branch |
| :--- | :--- | :--- |
| Full application with accounts, HTTP, MCP and WebSockets | `--stack master` | [`master`](https://github.com/orionis-framework/skeleton/tree/master) |
| Blank project **(default)** | `--stack blank` | [`blank_1.x`](https://github.com/orionis-framework/skeleton/tree/blank_1.x) |
| Server-rendered web application | `--stack ssr` | [`ssr_1.x`](https://github.com/orionis-framework/skeleton/tree/ssr_1.x) |
| JSON API | `--stack slim_api` | [`slim_api_1.x`](https://github.com/orionis-framework/skeleton/tree/slim_api_1.x) |
| Model Context Protocol server | `--stack slim_mcp` | [`slim_mcp_1.x`](https://github.com/orionis-framework/skeleton/tree/slim_mcp_1.x) |
| Queue worker and scheduled tasks | `--stack slim_worker` | [`slim_worker_1.x`](https://github.com/orionis-framework/skeleton/tree/slim_worker_1.x) |
| Real-time WebSocket service | `--stack slim_realtime` | [`slim_realtime_1.x`](https://github.com/orionis-framework/skeleton/tree/slim_realtime_1.x) |
| Inertia with Vue and TypeScript | `--stack inertia --frontend vue` | [`inertia_1.x`](https://github.com/orionis-framework/skeleton/tree/inertia_1.x) |
| Inertia with React and TSX | `--stack inertia --frontend react` | [`inertia_react_1.x`](https://github.com/orionis-framework/skeleton/tree/inertia_react_1.x) |
| Inertia with Svelte and TypeScript | `--stack inertia --frontend svelte` | [`inertia_svelte_1.x`](https://github.com/orionis-framework/skeleton/tree/inertia_svelte_1.x) |

<a id="inertia-with-vue-react-or-svelte"></a>

## Vue, React and Svelte with Inertia

Choose one command from a parent directory. Each creates a complete application with its own pages, Vite configuration, TypeScript entry point and npm lockfile. Inertia requires Orionis `>=1.24.0,<2.0`.

```bash
orionis new vue-app --stack inertia --frontend vue --migrate --no-interaction
orionis new react-app --stack inertia --frontend react --migrate --no-interaction
orionis new svelte-app --stack inertia --frontend svelte --migrate --no-interaction
```

The installer checks the frontend and lockfile without running npm scripts. React uses `resources/js/app.tsx`. Vue and Svelte use `resources/js/app.ts`. Each template sets the entry point in `config/inertia.py` and documents it in `.env.reference`.

Use [Node.js](https://nodejs.org/en/download) 24 with npm. The templates require Node.js 22.12 or later. In your new project, install the locked packages, including [`@orionis-framework/vite-plugin@1.0.0`](https://github.com/orionis-framework/plugin-vite), and check the client. This example uses React.

```bash
cd react-app
npm ci --include=dev
npm run check
uv run orionis serve --hot
```

Open the Orionis URL printed in the terminal. Orionis starts Vite alongside the application for hot module replacement. Press **Ctrl+C** to stop both servers. Follow the generated README for production builds.

With SQLite, `--migrate` creates the application and authentication tables. If you skipped migrations, run `uv run orionis migrate` and `uv run orionis auth:migrate` before registering at `/sign-up`. The development mailer saves verification messages under `storage/mail/`.

[Inertia guide](https://docs.orionis-framework.com/en/inertia/) · [Guía de Inertia](https://docs.orionis-framework.com/es/inertia/)

<a id="customize-the-installation"></a>

## Command-line options

Pass an option to skip its question. Use `orionis new --help` for the full reference.

| Option | Purpose |
| :--- | :--- |
| `--stack NAME` | Choose a [template](#templates). |
| `--frontend NAME` | Select `vue`, `react` or `svelte` for Inertia. Unattended Inertia installations default to Vue. |
| `--path PATH` | Set the full destination path. Choose an unused directory outside an existing `[tool.uv.workspace]`. |
| `--description TEXT`, `--author-name TEXT`, `--author-email EMAIL` | Set project metadata in `pyproject.toml`. |
| `--storage DRIVER` | Choose `local`, `s3`, `azure`, `gcs` or `all`. |
| `--database DRIVER` | Choose `sqlite`, `mysql`, `pgsql`, `oracle`, `sqlserver`, `redshift` or `all`. |
| `--default-storage DRIVER`, `--default-database DRIVER` | Choose the active disk or connection when installing all drivers. |
| `--git` / `--no-git` | Initialize Git or skip it. |
| `--migrate` / `--no-migrate` | Run schema migrations or skip them. Migrations leave seeders untouched. |
| `--no-interaction` | Use defaults for omitted values. Git and migrations run only when explicitly enabled. |
| `--no-color` | Use a monochrome terminal. The installer also respects `NO_COLOR`. |
| `--verbose` | Show additional installation diagnostics. |

## Project configuration

The installer writes `APP_NAME` and a new `APP_KEY` to `.env`. If the project name conflicts with a dependency, the installer appends `-app` to the distribution name in `pyproject.toml` until it is available. The application name stays the same.

- **SQLite and local storage** use `DB_CONNECTION="sqlite"`, `DB_DATABASE="database/database.sqlite"` and `FILESYSTEM_DISK="local"`. The SQLite path comes from the selected template.
- **MCP** templates set `CORS_ALLOW_ORIGINS="list:[]"`. Configure the allowed browser origins explicitly for Blank, Master, Inertia and Slim MCP.
- **External databases** need a host, port, database name and credentials. Oracle uses `DB_SERVICE_NAME`. Check the connection before running migrations.
- **Cloud storage** selects the active disk. Add credentials and provider settings from the template's configuration reference.

Keep `.env` private and commit `uv.lock` with your application. See `.env.reference` for optional settings. Older templates may supply `.env.example` or `env.example` instead.

## Run your project

From the project directory, list the available commands and run the sample tests. `uv run python reactor list` invokes the same framework CLI as `uv run orionis list`.

```bash
uv run orionis list
uv run orionis tests
```

To confirm that uv selected the project's own interpreter, run the following check. Expect Python 3.14.x and `True`.

```bash
uv run --locked python -c "import sys; from pathlib import Path; print(sys.version.split()[0]); print(Path(sys.prefix) == (Path.cwd() / '.venv').resolve())"
```

For HTTP, SSR, MCP and real-time applications, start the server with `uv run orionis serve`. For Inertia, use `uv run orionis serve --hot`.

Slim Worker uses a database queue by default. Create the queue tables if you skipped migrations, then start the worker. Run `uv run orionis schedule:work` in another terminal for scheduled tasks.

```bash
uv run orionis queue:migrate
uv run orionis queue:work
```

## Installation safeguards

The installer accepts only official catalog entries. It verifies the selected branch and remote revision, inspects files in a private staging directory and rejects redirects, submodules and preconfigured runtime files. It stops if the branch or frontend is inconsistent. Review the selected source before confirming. Branches can change and the application runs Python code from that repository.

A reservation prevents concurrent installations at the same destination. If setup fails before the installer creates the project directory, it cleans up the staging files. If the project directory already contains the generated application, the installer preserves it and reports recovery steps. Inspect those files before retrying.

<a id="verify-the-installer"></a>

## Development

To try the latest changes from `master` without replacing an installed release, run the installer directly from GitHub.

```bash
uvx --python 3.14 --from git+https://github.com/orionis-framework/installer.git@master orionis new
```

From a checkout of the installer, use Python 3.14 and uv to run the full-screen interface locally.

```bash
uv sync --locked
uv run orionis new
```

Run the checks from the same checkout.

```bash
uv run --no-sync ruff check src scripts tests
uv run --no-sync ruff format --check src scripts tests
uv run --no-sync mypy
uv run --no-sync pytest -m "not smoke"
```

To include the full template matrix, set `ORIONIS_SKELETON_AUDIT` to a directory containing clean checkouts of all ten branches. Use the checkout names in [CI](https://github.com/orionis-framework/installer/blob/master/.github/workflows/ci.yml), including `inertia`, `inertia_react` and `inertia_svelte`. Set `ORIONIS_REAL_SMOKE=1` as well to run `uv run --no-sync pytest -m smoke`. These tests use GitHub and the package index, create disposable projects and run SQLite migrations.

Build and test the packaged command with `uv build --no-sources` and `uv run --no-sync python scripts/verify_distribution.py`. The [frontend verifier](https://github.com/orionis-framework/installer/blob/master/scripts/verify_inertia_preview.py) checks all three TypeScript clients, browser and SSR builds, the Vite development server and the generated application.

CI runs on Ubuntu and Windows for pushes to `master`, pull requests targeting `master` and tags. To include macOS, open the [CI workflow](https://github.com/orionis-framework/installer/actions/workflows/ci.yml), choose **Run workflow** on `master` and select **Also test on macOS with Python 3.14**. The optional job can fail without blocking the workflow.

## Contributing

<a href="https://orionis-framework.com/en/cosmo/"><img align="right" width="78" src="https://raw.githubusercontent.com/orionis-framework/.github/main/profile/assets/cosmo-wave.webp" alt="Meet Cosmo, the Orionis mascot" /></a>

Share an idea in [Discussions](https://github.com/orgs/orionis-framework/discussions) or [report a bug](https://github.com/orionis-framework/installer/issues) with the installer version, your operating system, the selected template and a minimal reproduction. Remove credentials and private paths from terminal output before sharing it.

[Application templates](https://github.com/orionis-framework/skeleton) · [Framework](https://github.com/orionis-framework/framework) · [Contribution guide](https://docs.orionis-framework.com/en/contribute/guide/) · [Sponsor Orionis](https://github.com/sponsors/rmunate)

---

<p align="center">
  Created and maintained by <a href="https://github.com/rmunate">Raúl Mauricio Uñate Castro</a><br />
  Released under the <a href="https://github.com/orionis-framework/installer/blob/master/LICENCE">MIT license</a>.
</p>
