<h1 align="center">Orionis Installer</h1>

<p align="center">
  Create a Python application from one of ten official Orionis templates.<br />
  Choose the stack, review the plan and start with an isolated environment.
</p>

<p align="center">
  <a href="#create-a-project">Get started</a> &nbsp;·&nbsp;
  <a href="#templates">Templates</a> &nbsp;·&nbsp;
  <a href="#inertia-with-vue-react-or-svelte">Inertia</a> &nbsp;·&nbsp;
  <a href="#customize-the-installation">Options</a> &nbsp;·&nbsp;
  <a href="https://github.com/orionis-framework/framework">Framework</a>
</p>

<p align="center">
  <img src="https://raw.githubusercontent.com/orionis-framework/installer/main/.github/assets/installer.svg" alt="The Orionis installer previews a React project on inertia_react_1.x with SQLite and local storage" width="860" />
</p>

## Create a project

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and
[Git](https://git-scm.com/downloads). uv manages Python **3.14.x** and your project's dependencies.

To try the installer from this branch, run

```bash
uvx --python 3.14 --from git+https://github.com/orionis-framework/installer.git@main orionis new blog
```

For the latest packaged release, use

```bash
uvx --python 3.14 --from orionis-installer orionis new blog
```

Use the arrow keys to explore the templates and Enter to select one. Inertia
offers a second choice of frontend. Review the branch, destination, storage and
database before confirming. The defaults are **Blank**, local storage and SQLite.
Use `--no-color` for plain output or `--no-interaction` for automation.

With SQLite and local storage, the generated `.env` has five core settings.
For a project named `blog`, these are `APP_NAME`, a newly generated `APP_KEY`,
`DB_CONNECTION="sqlite"`, `DB_DATABASE="database/database.sqlite"`, and
`FILESYSTEM_DISK="local"`. The SQLite path comes from the selected skeleton.
Blank, Master, Inertia and Slim MCP also set `CORS_ALLOW_ORIGINS="list:[]"` to keep
their MCP browser-origin allowlist empty until you configure it.
The root `.env.reference` lists the optional settings you can add later.
An older skeleton that supplies only `.env.example` or `env.example` keeps
that file as its reference.

Choosing an external database adds its host, port, username and database name.
Oracle uses `DB_SERVICE_NAME` for its service. Enter your own credentials before
connecting. Choosing cloud storage sets the active disk. Add its connection
settings from the reference when you configure the service.

Python and dependencies live in the project's `.venv`, with versions recorded
in `uv.lock`. At the end, you can initialize Git and run database migrations.

Choose a new destination outside an existing `[tool.uv.workspace]`. The
installer creates an independent lockfile and environment for each application.
The name you select becomes `APP_NAME`. If a dependency already uses that name
(for example, `httpx`), the installer appends `-app` to the distribution name
in `pyproject.toml` until it is available.

From the new project directory, check the environment and run its sample tests.

```bash
uv run --locked python -c "import sys; from pathlib import Path; print(sys.version.split()[0]); print(Path(sys.prefix) == (Path.cwd() / '.venv').resolve())"
uv run orionis tests
```

Expect Python 3.14.x, `True`, and a passing suite for the selected stack.
Keep `.env` private and commit `uv.lock` with your application.

## Templates

The installer clones the selected branch of the official skeleton repository.

| Arguments after `--stack` | Branch | Purpose |
| --- | --- | --- |
| `master` | `master` | Full application with the framework's reference structure. |
| `blank` | `blank_1.x` | Minimal foundation for a new project (default). |
| `ssr` | `ssr_1.x` | Server-side rendered applications. |
| `slim_api` | `slim_api_1.x` | Lightweight HTTP APIs. |
| `slim_mcp` | `slim_mcp_1.x` | Model Context Protocol applications. |
| `slim_worker` | `slim_worker_1.x` | Background jobs and scheduled tasks. |
| `slim_realtime` | `slim_realtime_1.x` | WebSocket applications. |
| `inertia --frontend vue` | [`inertia_1.x`](https://github.com/orionis-framework/skeleton/tree/inertia_1.x) | Vue with TypeScript (Inertia default). |
| `inertia --frontend react` | [`inertia_react_1.x`](https://github.com/orionis-framework/skeleton/tree/inertia_react_1.x) | React with TSX. |
| `inertia --frontend svelte` | [`inertia_svelte_1.x`](https://github.com/orionis-framework/skeleton/tree/inertia_svelte_1.x) | Svelte with TypeScript. |

### Inertia with Vue, React or Svelte

Each choice clones a complete application with its own pages, Vite configuration,
TypeScript entry point and npm lockfile. The installer uses Orionis 1.24.0 or
later in the 1.x series. To use the installer from this repository as a command,
install it once with uv and choose one example.

```sh
uv tool install --python 3.14 git+https://github.com/orionis-framework/installer.git@main

orionis new vue-app --stack inertia --frontend vue --migrate --no-interaction
orionis new react-app --stack inertia --frontend react --migrate --no-interaction
orionis new svelte-app --stack inertia --frontend svelte --migrate --no-interaction
```

`--frontend` applies only to `--stack inertia`. Omitting it in non-interactive mode
selects Vue. The installer checks the client and its npm lockfile without running
npm scripts. The entry point is `resources/js/app.tsx` for React and
`resources/js/app.ts` for Vue and Svelte. Each template keeps the corresponding
default in `config/inertia.py` and documents it in `.env.reference`.

For frontend development, use Node.js 24 with npm (minimum Node.js 22.12).
From the generated project, install the locked packages, including
`@orionis-framework/vite-plugin@1.0.0`, and start the development server.

```sh
cd react-app
npm ci --include=dev
npm run check
uv run orionis serve --hot
```

Open the Orionis URL printed in the terminal. Orionis runs Vite alongside
the application for hot module replacement. Stop both with Ctrl+C.
For production builds, follow the generated README.

With SQLite, `--migrate` runs the application and authentication migrations.
If you skipped this step, run `uv run orionis migrate` and
`uv run orionis auth:migrate` before registering at `/sign-up`.
Development verification messages are saved under `storage/mail/`.

## Installation safeguards

The installer accepts only catalog entries from the official
[skeleton repository](https://github.com/orionis-framework/skeleton).
It verifies the branch and its remote revision, checks the files in a private
staging directory, and rejects redirects, submodules and preconfigured runtime
files. It stops if the selected branch or frontend is inconsistent.
Review the selected source before confirming. Branches can receive updates
and the generated application runs Python code from that repository.

Choose an unused directory. A reservation prevents two installer processes
from using the same destination. If setup fails before publication, the installer
cleans its staging directory. If the destination was already created, it
preserves the files there and reports recovery steps. Inspect them before retrying.

## Customize the installation

Pass options directly to skip the corresponding questions:

```bash
uvx --python 3.14 --from orionis-installer orionis new api --stack slim_api --no-interaction
```

| Option | Purpose |
| --- | --- |
| `--stack NAME` | Select an application stack. |
| `--frontend NAME` | Select `vue`, `react` or `svelte` for Inertia projects. |
| `--path PATH` | Set the destination directory; it must not already exist. |
| `--storage DRIVER` | Choose `local`, `s3`, `azure`, `gcs` or `all`. |
| `--database DRIVER` | Choose `sqlite`, `mysql`, `pgsql`, `oracle`, `sqlserver`, `redshift` or `all`. |
| `--git / --no-git` | Initialize Git or skip it. |
| `--migrate / --no-migrate` | Run database migrations or skip them. |
| `--no-interaction` | Skip all prompts and use defaults for unspecified options. |

With `all`, use `--default-storage` and `--default-database` to select the active
drivers. In non-interactive mode, Git and migrations run only when explicitly enabled.

Configure external database and cloud storage credentials in `.env`.
For all available options:

```bash
uvx --python 3.14 --from orionis-installer orionis new --help
```

## Run your project

Use `uv run orionis` from the application directory. Existing integrations that
invoke `python reactor` with the project's interpreter use the same framework CLI.
Start an HTTP, SSR, MCP or realtime application from the project directory.

```bash
cd blog
uv run orionis serve
```

Apply pending application migrations with the same CLI.

```bash
uv run orionis migrate
```

Slim Worker uses the database queue by default. Initialize the queue tables and
start the worker from its project directory.

```bash
uv run orionis queue:migrate
uv run orionis queue:work
```

## Verify the installer

Pushes and pull requests run the test suite on Ubuntu and Windows.
To include macOS, open the [CI workflow](https://github.com/orionis-framework/installer/actions/workflows/ci.yml),
choose **Run workflow** on `main` and select **Also test on macOS with Python 3.14**.
The optional macOS job can fail without failing the workflow.

Run the tests from a checkout with Python 3.14 and uv.

```sh
uv sync --locked
uv run --no-sync ruff check src scripts tests
uv run --no-sync ruff format --check src scripts tests
uv run --no-sync mypy
uv run --no-sync pytest -m "not smoke"
```

For the full matrix, point `ORIONIS_SKELETON_AUDIT` at a directory containing clean
checkouts of all ten branches. Use the directory names from
[CI](.github/workflows/ci.yml), including `inertia`, `inertia_react` and `inertia_svelte`.
With that variable set, the previous pytest command includes the template checks.
Set `ORIONIS_REAL_SMOKE=1` as well to run `uv run --no-sync pytest -m smoke`.
These tests use GitHub and the package index, create disposable projects
and run migrations against SQLite.

Build the wheel and test the installed executable separately with
`uv build --no-sources` and `uv run --no-sync python scripts/verify_distribution.py`.
The [frontend verifier](scripts/verify_inertia_preview.py) uses disposable
copies to check the three TypeScript clients, their browser and SSR builds,
the Vite dev server and the generated application.
