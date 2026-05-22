# CLAUDE.md - Base Intructions for the Telegram Skill, Client API Server and Wrapper Script Project

## Project Documentantation

Project specifications and dev documentation can be found in the `docs/` folder.


## Key Components

* Docker
* uv
* Telethon (https://github.com/lonamiwebs/telethon – Python 3 MTProto library to interact with Telegram's API as a user)
* Our API server that wraps Telethon
* Thin shell wrapper for AP calls


## Building and Running

We build, test and run the API server only via Docker!

### Layout

* `api/` — the Python API server (FastAPI + Telethon). Contains the `Dockerfile`,
  `pyproject.toml`, and `uv.lock`.
* `docker-compose.yml` — at the repo root; builds and runs the `api` service.
* `data/` — bind-mounted into the container at `/data` for file-based Telegram
  sessions.
* `skill/telegram-usage/scripts/telegram-cli.sh` — host-side CLI wrapper that
  calls the API over HTTP. It is NOT containerized.

### Setup

Copy `.env.example` to `.env` and fill in the credentials from
my.telegram.org/apps:

```sh
cp .env.example .env
```

Relevant `.env` keys:

* `TELEGRAM_APP_ID`, `TELEGRAM_API_HASH` — required API credentials.
* `TELEGRAM_SESSION` — optional StringSession; if empty, a file-based session is
  used under `./data`.
* `TELEGRAM_SESSION_NAME` — file session name (`./data/<name>.session`).
* `API_PORT` — host port the API is exposed on (default `8108`).

### Build

```sh
docker compose build
```

Dependencies are pinned in `api/uv.lock`. After changing `api/pyproject.toml`,
regenerate the lock via Docker (we do not run `uv` on the host):

```sh
docker run --rm -v "$PWD/api":/app -w /app \
  ghcr.io/astral-sh/uv:python3.12-bookworm-slim uv lock
```

### Run

```sh
docker compose up -d        # start in the background
docker compose logs -f api  # tail logs
docker compose down         # stop and remove
```

Once running, the API is available on the host at `http://localhost:${API_PORT}`
(default `http://localhost:8108`):

* `GET /health` — liveness/config check.
* `GET /docs` — auto-generated OpenAPI docs.

```sh
curl -s http://localhost:8108/health
```


## Project Task Management

Taskboard project: `telegram-mcp`
Taskboard board: `main`

**Use tasks to manage development process, keep the task boards updated!**
