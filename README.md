<h1 align="center">Orionis Framework</h1>

<p align="center">
  <img src="https://orionis-framework.com/favicon.svg" alt="Orionis Framework" width="180" />
</p>

<p align="center">
Create Orionis applications with a guided setup for your stack, database and storage.
</p>

## Requirements

- [uv](https://docs.astral.sh/uv/getting-started/installation/)
- [Git](https://git-scm.com/downloads)

uv manages Python **3.14.x** and the project's dependencies.

## Create a project

```bash
uvx --python 3.14 --from orionis-installer orionis new blog
```

Choose a stack, enter the project details, select your drivers and confirm the
installation. The defaults are **Blank**, local storage and SQLite.

With SQLite and local storage, the generated `.env` has five core settings.
For a project named `blog`, these are `APP_NAME`, a newly generated `APP_KEY`,
`DB_CONNECTION="sqlite"`, `DB_DATABASE="database/database.sqlite"`, and
`FILESYSTEM_DISK="local"`. The SQLite path comes from the selected skeleton.
Blank, Master and Slim MCP also set `CORS_ALLOW_ORIGINS="list:[]"` to keep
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

## Stacks

The installer clones the selected branch of the official skeleton repository.

| Stack | Branch | Purpose |
| --- | --- | --- |
| `master` | `master` | Full application with the framework's reference structure. |
| `blank` | `blank_1.x` | Minimal foundation for a new project (default). |
| `ssr` | `ssr_1.x` | Server-side rendered applications. |
| `slim_api` | `slim_api_1.x` | Lightweight HTTP APIs. |
| `slim_mcp` | `slim_mcp_1.x` | Model Context Protocol applications. |
| `slim_worker` | `slim_worker_1.x` | Background jobs and scheduled tasks. |
| `slim_realtime` | `slim_realtime_1.x` | WebSocket applications. |

## Customize the installation

Pass options directly to skip the corresponding questions:

```bash
uvx --python 3.14 --from orionis-installer orionis new api --stack slim_api --no-interaction
```

| Option | Purpose |
| --- | --- |
| `--stack NAME` | Select an application stack. |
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
