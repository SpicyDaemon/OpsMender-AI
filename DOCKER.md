# Docker Dev Environment

## First Time Setup

```bash
# Build the container
docker compose build

# Start and enter the container
docker compose run --rm opsmender-dev
```

On startup the container drops you into a bash shell with the Python + Node toolchain ready.

---

## Daily Usage

```bash
# Start dev environment
docker compose run --rm opsmender-dev

# Inside the container: run tests
uv run pytest

# Inside the container: lint
uv run ruff check .

# Inside the container: manually run session script
./test-session.sh
```

---

## Adding Dependencies

Inside the container:
```bash
uv add <package>
```

This updates `pyproject.toml` and `uv.lock`. Since the project folder is mounted as a volume, changes sync back to your Windows machine automatically.

---

## Rebuilding

Only needed if you change the Dockerfile:
```bash
docker compose build --no-cache
```

---

## File Sync

The entire project folder is mounted into the container at `/app`. This means:
- Edit files in VS Code on Windows → changes appear instantly inside the container
- Create files inside the container → they appear on Windows immediately
- No need to rebuild the image when you change code

---

## Environment Variables

Copy `.env.example` to `.env` and fill in your API keys:
```bash
cp .env.example .env
```

Then update `docker-compose.yml` to use `.env` instead of `.env.example`.

Integration connector addresses must use https. A lab whose services
(Jenkins, Argo CD and the like) answer on plain http needs
`OPSMENDER_CONNECTOR_ALLOW_HTTP=true` in `.env`; without it an existing
`http://` connector stops working after an upgrade. `opsmender doctor` lists
the enabled connectors whose address is refused.

---

## Production-like Deployment (Single Container)

For a deployment that mirrors production (Frontend + Backend + Database), use the configurations in the `docker/` directory.

```bash
# Start the full stack (App + Postgres)
docker compose -f docker/docker-compose.yml up -d

# Run migrations (if not automatic)
docker compose -f docker/docker-compose.yml exec app python -m alembic upgrade head

# Check the deployment and see the server log's recent warnings and errors
# (docs/wiki/troubleshooting.md)
docker compose -f docker/docker-compose.yml exec app python -m cli.opsmender doctor
```

This setup:
1. Builds a single-container image for the App (Next.js static export served by FastAPI).
2. Sets up a persistent PostgreSQL database.
3. Automatically applies database migrations on startup.
4. Uses environment variables from the root `.env` file.

Before an upgrade, read the release's CHANGELOG entries. When one says to
stop every process of the earlier release first, stop `app` before the new
one starts, as the README's [Upgrading](README.md#upgrading) section shows.

Behind a reverse proxy, set `FORWARDED_ALLOW_IPS` in `.env` to the proxy's
address so the app sees each client's real address; sign-in limits count per
address (see `docs/wiki/auth-guide.md`).

After an upgrade, a browser tab left open on the old version reloads its page
once when it asks for a script the new version no longer has. The app tells
browsers to check its pages and route data with the server on every use and
to keep the files under `/_next/static/`, whose names change with their
content, for good. A reverse proxy or CDN in front must not cache the pages
or the `.txt` route data, and may cache `/_next/static/` for as long as it
likes.
