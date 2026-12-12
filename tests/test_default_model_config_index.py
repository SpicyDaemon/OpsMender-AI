"""M1-220: a database constraint keeps at most one default model config per
workspace.

A partial unique index on ``model_configs (org_id) WHERE is_default``
refuses a second default, in a database the migration upgrades and in one
built from the models. The migration first keeps, in each workspace, the
default the server already used and clears the flag on the others. Every
writer clears the old default before it sets the new one; a choice of
default refused because a writer that does not take turns set another one
meanwhile answers 409. Parallel writers and the migration on PostgreSQL are
in ``tests/test_default_model_config_postgres.py``.
"""

from __future__ import annotations

import asyncio
import importlib
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.api.deps import get_current_session_factory
from backend.db.models import Base, ModelConfig, Organization
from backend.db.repos import DEFAULT_CHANGED_MEANWHILE, ModelConfigRepo
from backend.db.seed import seed as seed_development
from cli.opsmender import main as cli_main
from tests.test_role_access import _headers, client as _client_fixture

client = pytest.fixture(_client_fixture.__wrapped__)

MIGRATION = "backend.db.migrations.versions.89d04b399d90_one_default_model_config"
INDEX = "uq_model_config_default"
INDEX_SQL = (
    "CREATE UNIQUE INDEX uq_model_config_default ON model_configs (org_id) "
    "WHERE is_default"
)
T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)

# Per workspace: its configs as (id, marked default, enabled, minutes after
# T0), and the one left marked default by the upgrade. Ids sort the other
# way from creation times where that matters, so an order by id alone, or by
# creation time alone, would keep another config.
WORKSPACES = {
    "several defaults": [
        (0x10, True, False, 0),  # the earliest, but disabled
        (0x30, True, True, 5),
        (0x20, True, True, 5),  # enabled, earliest of those, lower id: kept
        (0x05, True, True, 10),  # the lowest id, created later
        (0x01, False, True, -60),
    ],
    "two enabled defaults": [(0x60, True, True, 60), (0x70, True, True, 0)],
    "one disabled default": [(0x40, True, False, 0), (0x41, False, True, -5)],
    "no default": [(0x50, False, True, 0), (0x51, False, False, 1)],
}
KEPT = {
    "several defaults": 0x20,
    "two enabled defaults": 0x70,
    "one disabled default": 0x40,
    "no default": None,
}


def _id(n: int) -> uuid.UUID:
    return uuid.UUID(int=n)


def _org(n: int) -> uuid.UUID:
    return _id(0x1000 + n)


ORGS = {name: _org(n) for n, name in enumerate(WORKSPACES)}


# ---------------------------------------------------------------------------
# The migration on SQLite
# ---------------------------------------------------------------------------


@pytest.fixture
def before(tmp_path):
    """A database as the release before left it: every table, no index."""
    path = (tmp_path / "before.db").as_posix()
    engine = sa.create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        connection.exec_driver_sql(f"DROP INDEX {INDEX}")
    yield SimpleNamespace(engine=engine, url=f"sqlite+aiosqlite:///{path}")
    engine.dispose()


def _fill(engine) -> None:
    with engine.begin() as connection:
        for n, (workspace, rows) in enumerate(WORKSPACES.items()):
            connection.execute(
                Organization.__table__.insert().values(
                    id=_org(n), name=workspace, slug=f"workspace-{n}"
                )
            )
            connection.execute(
                ModelConfig.__table__.insert(),
                [
                    {
                        "id": _id(config),
                        "org_id": _org(n),
                        "name": f"config-{config:x}",
                        "provider": "ollama",
                        "model_id": "m",
                        "is_default": default,
                        "is_active": active,
                        "created_at": T0 + timedelta(minutes=minutes),
                    }
                    for config, default, active, minutes in rows
                ],
            )


def _migrate(engine, monkeypatch, step: str) -> None:
    module = importlib.import_module(MIGRATION)
    with engine.begin() as connection:
        monkeypatch.setattr(
            module, "op", Operations(MigrationContext.configure(connection))
        )
        getattr(module, step)()


def _defaults(engine) -> dict[uuid.UUID, list[uuid.UUID]]:
    found: dict[uuid.UUID, list[uuid.UUID]] = {org: [] for org in ORGS.values()}
    with engine.connect() as connection:
        for org_id, config_id in connection.execute(
            sa.select(ModelConfig.org_id, ModelConfig.id)
            .where(ModelConfig.is_default)
            .order_by(ModelConfig.id)
        ):
            found.setdefault(org_id, []).append(config_id)
    return found


def _rows_but_the_flag(engine) -> list[dict]:
    with engine.connect() as connection:
        rows = connection.execute(
            sa.select(ModelConfig.__table__).order_by(ModelConfig.id)
        ).mappings()
        return [{k: v for k, v in row.items() if k != "is_default"} for row in rows]


def _index_sql(engine) -> str | None:
    with engine.connect() as connection:
        return connection.execute(
            sa.text("SELECT sql FROM sqlite_master WHERE type = 'index' AND name = :n"),
            {"n": INDEX},
        ).scalar_one_or_none()


async def _used_by_the_server(url: str) -> dict[uuid.UUID, list[uuid.UUID]]:
    engine = create_async_engine(url)
    try:
        async with async_sessionmaker(engine)() as db:
            used = {}
            for org_id in ORGS.values():
                default = await ModelConfigRepo.get_default(db, org_id)
                used[org_id] = [] if default is None else [default.id]
            return used
    finally:
        await engine.dispose()


def _insert_config(engine, org_id: uuid.UUID, name: str, *, is_default: bool):
    with engine.begin() as connection:
        connection.execute(
            ModelConfig.__table__.insert().values(
                org_id=org_id,
                name=name,
                provider="ollama",
                model_id="m",
                is_default=is_default,
            )
        )


def test_the_upgrade_keeps_the_default_the_server_used(before, monkeypatch):
    _fill(before.engine)
    rows = _rows_but_the_flag(before.engine)
    used = asyncio.run(_used_by_the_server(before.url))

    _migrate(before.engine, monkeypatch, "upgrade")

    expected = {
        ORGS[name]: [] if kept is None else [_id(kept)] for name, kept in KEPT.items()
    }
    assert used == expected
    assert _defaults(before.engine) == expected
    # Only the flag changed, and no row went.
    assert _rows_but_the_flag(before.engine) == rows
    assert _index_sql(before.engine) == INDEX_SQL


def test_the_upgrade_of_an_empty_table(before, monkeypatch):
    _migrate(before.engine, monkeypatch, "upgrade")

    assert _rows_but_the_flag(before.engine) == []
    assert _index_sql(before.engine) == INDEX_SQL


def test_the_models_build_the_index_the_migration_builds(tmp_path):
    engine = sa.create_engine(f"sqlite:///{(tmp_path / 'built.db').as_posix()}")
    Base.metadata.create_all(engine)
    try:
        assert _index_sql(engine) == INDEX_SQL
    finally:
        engine.dispose()


@pytest.mark.parametrize("built_by", ["the migration", "the models"])
def test_a_second_default_in_a_workspace_is_refused(
    before, tmp_path, monkeypatch, built_by
):
    if built_by == "the migration":
        _fill(before.engine)
        _migrate(before.engine, monkeypatch, "upgrade")
        engine = before.engine
    else:
        engine = sa.create_engine(f"sqlite:///{(tmp_path / 'built.db').as_posix()}")
        Base.metadata.create_all(engine)
        _fill_one_default_each(engine)

    with pytest.raises(sa.exc.IntegrityError):
        _insert_config(engine, ORGS["two enabled defaults"], "second", is_default=True)
    # A first default elsewhere, and configs not marked default, are taken.
    _insert_config(engine, ORGS["no default"], "first", is_default=True)
    _insert_config(engine, ORGS["two enabled defaults"], "plain", is_default=False)
    _insert_config(engine, ORGS["two enabled defaults"], "plain-2", is_default=False)
    assert len(_defaults(engine)[ORGS["no default"]]) == 1
    if engine is not before.engine:
        engine.dispose()


def _fill_one_default_each(engine) -> None:
    with engine.begin() as connection:
        for name, org_id in ORGS.items():
            connection.execute(
                Organization.__table__.insert().values(
                    id=org_id, name=name, slug=f"built-{org_id.hex[-4:]}"
                )
            )
    _insert_config(engine, ORGS["two enabled defaults"], "only", is_default=True)


def test_the_downgrade_drops_the_index_and_restores_no_flag(before, monkeypatch):
    _fill(before.engine)
    _migrate(before.engine, monkeypatch, "upgrade")
    kept = _defaults(before.engine)

    _migrate(before.engine, monkeypatch, "downgrade")

    assert _index_sql(before.engine) is None
    assert _defaults(before.engine) == kept
    _insert_config(
        before.engine, ORGS["two enabled defaults"], "again", is_default=True
    )
    assert len(_defaults(before.engine)[ORGS["two enabled defaults"]]) == 2


# ---------------------------------------------------------------------------
# The writers, with the index in place
# ---------------------------------------------------------------------------


async def _org_id(client, headers) -> uuid.UUID:
    me = await client.get("/auth/me", headers=headers)
    return uuid.UUID(me.json()["primary_org_id"])


async def _default_names(db, org_id: uuid.UUID) -> list[str]:
    rows = await db.execute(
        sa.select(ModelConfig.name)
        .where(ModelConfig.org_id == org_id, ModelConfig.is_default)
        .order_by(ModelConfig.name)
    )
    return list(rows.scalars())


def _accept_any_model(monkeypatch) -> None:
    monkeypatch.setattr(
        "backend.api.routes.config.ProviderRegistry.validate_model_config",
        lambda self, **kwargs: SimpleNamespace(warnings=[]),
    )


async def test_the_models_page_writers_keep_one_default(client, monkeypatch):
    _accept_any_model(monkeypatch)
    h = await _headers(client)
    org_id = await _org_id(client, h["admin"])
    async with get_current_session_factory()() as db:
        first = await ModelConfigRepo.create(
            db, org_id, name="first", provider="ollama", model_id="m", is_default=True
        )
        await ModelConfigRepo.create(
            db, org_id, name="second", provider="ollama", model_id="m"
        )
        await db.commit()

    async def put(name: str):
        body = {"name": name, "provider": "ollama", "model_id": "m"}
        return await client.put("/config/model", json=body, headers=h["admin"])

    steps = [
        (lambda: put("third"), "third"),  # a new config made the default
        (
            lambda: client.post(
                f"/models/configs/{first.id}/set-default", headers=h["admin"]
            ),
            "first",
        ),
        (lambda: put("third"), "third"),  # an existing config made it again
        (lambda: put("third"), "third"),  # the default saved again
    ]
    for call, default in steps:
        response = await call()
        assert response.status_code == 200, response.text
        async with get_current_session_factory()() as db:
            assert await _default_names(db, org_id) == [default]


def _cli_workspace(tmp_path, monkeypatch):
    """A SQLite database whose one workspace has the default "old", with the
    CLI pointed at it. Returns the env file and a runner for reads."""
    url = f"sqlite+aiosqlite:///{(tmp_path / 'cli.db').as_posix()}"
    env_file = tmp_path / ".env"
    env_file.write_text("OPSMENDER_TIER=2\n", encoding="utf-8")
    monkeypatch.setenv("OPSMENDER_DATABASE_URL", url)
    monkeypatch.setattr(
        "cli.opsmender.ProviderRegistry.validate_model_config",
        lambda self, **kwargs: SimpleNamespace(warnings=[]),
    )

    def read(work):
        async def run():
            engine = create_async_engine(url)
            try:
                async with async_sessionmaker(engine, expire_on_commit=False)() as db:
                    return await work(db)
            finally:
                await engine.dispose()

        return asyncio.run(run())

    async def start(db):
        await (await db.connection()).run_sync(Base.metadata.create_all)
        db.add(Organization(id=_org(0), name="Main", slug="main"))
        await db.flush()
        await ModelConfigRepo.create(
            db, _org(0), name="old", provider="ollama", model_id="m", is_default=True
        )
        await db.commit()

    read(start)
    return env_file, read


def _cli_set(env_file, model_id: str) -> int:
    args = ["--config", str(env_file), "config", "model", "set"]
    args += ["--provider", "ollama", "--model-id", model_id]
    with pytest.raises(SystemExit) as done:
        cli_main(args)
    return done.value.code


def test_the_cli_keeps_one_default(tmp_path, monkeypatch):
    env_file, read = _cli_workspace(tmp_path, monkeypatch)
    for model_id in ("llama3.2", "qwen3", "llama3.2"):
        assert _cli_set(env_file, model_id) == 0
        names = read(lambda db: _default_names(db, _org(0)))
        assert names == [f"ollama:{model_id}"]


async def test_the_development_seed_leaves_one_default(tmp_path):
    url = f"sqlite+aiosqlite:///{(tmp_path / 'dev.db').as_posix()}"
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        await seed_development(url)
        async with async_sessionmaker(engine)() as db:
            org_id = (await db.execute(sa.select(Organization.id))).scalar_one()
            assert await _default_names(db, org_id) == ["claude-sonnet"]
    finally:
        await engine.dispose()


async def _skip_the_clear(db, org_id, *, but=None) -> None:
    """A writer that does not take turns marked another config default
    after this one's clear: the clear leaves it, as it would."""


async def test_a_choice_refused_by_the_index_answers_409(client, monkeypatch):
    h = await _headers(client)
    org_id = await _org_id(client, h["admin"])
    async with get_current_session_factory()() as db:
        await ModelConfigRepo.create(
            db, org_id, name="theirs", provider="ollama", model_id="m", is_default=True
        )
        ours = await ModelConfigRepo.create(
            db, org_id, name="ours", provider="ollama", model_id="m"
        )
        await db.commit()
    monkeypatch.setattr(
        ModelConfigRepo, "_clear_defaults", staticmethod(_skip_the_clear)
    )

    response = await client.post(
        f"/models/configs/{ours.id}/set-default", headers=h["admin"]
    )

    assert response.status_code == 409, response.text
    assert response.json()["detail"] == DEFAULT_CHANGED_MEANWHILE
    async with get_current_session_factory()() as db:
        assert await _default_names(db, org_id) == ["theirs"]


async def test_a_saved_default_refused_by_the_index_answers_409(client, monkeypatch):
    _accept_any_model(monkeypatch)
    h = await _headers(client)
    org_id = await _org_id(client, h["admin"])
    async with get_current_session_factory()() as db:
        await ModelConfigRepo.create(
            db, org_id, name="theirs", provider="ollama", model_id="m", is_default=True
        )
        await db.commit()
    monkeypatch.setattr(
        ModelConfigRepo, "_clear_defaults", staticmethod(_skip_the_clear)
    )

    response = await client.put(
        "/config/model",
        json={"name": "ours", "provider": "ollama", "model_id": "m"},
        headers=h["admin"],
    )

    assert response.status_code == 409, response.text
    assert response.json()["detail"] == DEFAULT_CHANGED_MEANWHILE
    async with get_current_session_factory()() as db:
        assert await _default_names(db, org_id) == ["theirs"]
        # Nothing of the refused save is kept.
        assert await ModelConfigRepo.get_by_name(db, org_id, "ours") is None


def test_a_cli_default_refused_by_the_index_says_so(tmp_path, monkeypatch, capsys):
    env_file, read = _cli_workspace(tmp_path, monkeypatch)
    monkeypatch.setattr(
        ModelConfigRepo, "_clear_defaults", staticmethod(_skip_the_clear)
    )

    assert _cli_set(env_file, "qwen3") == 1

    err = capsys.readouterr().err
    assert f"Model config command failed: {DEFAULT_CHANGED_MEANWHILE}" in err
    assert "database unavailable" not in err
    assert read(lambda db: _default_names(db, _org(0))) == ["old"]
    # Nothing of the refused save is kept.
    saved = read(lambda db: ModelConfigRepo.get_by_name(db, _org(0), "ollama:qwen3"))
    assert saved is None


# ---------------------------------------------------------------------------
# The order the writers lock in (M1-236)
# ---------------------------------------------------------------------------

LOCK_IN_ID_ORDER = "ORDER BY model_configs.id FOR NO KEY UPDATE"


@pytest.mark.parametrize("writer", ["create", "choose", "save", "save as default"])
async def test_a_writer_of_the_default_locks_the_configs_in_id_order_first(
    tmp_path, writer
):
    """An AI session start locks a workspace's configs in id order. A writer
    of the default locks them in that order before it reads or writes one,
    so on PostgreSQL the two cannot deadlock (run there in
    tests/test_default_model_config_postgres.py). SQLite renders no lock, so
    the statements are read as PostgreSQL gets them."""
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{(tmp_path / 'order.db').as_posix()}"
    )
    sent: list[str] = []

    @sa.event.listens_for(engine.sync_engine, "before_execute")
    def _record(connection, statement, *args) -> None:
        sent.append(str(statement.compile(dialect=postgresql.dialect())))

    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            db.add(Organization(id=_org(0), name="Main", slug="main"))
            await db.flush()
            await ModelConfigRepo.create(
                db,
                _org(0),
                name="old",
                provider="ollama",
                model_id="m",
                is_default=True,
            )
            other = await ModelConfigRepo.create(
                db, _org(0), name="other", provider="ollama", model_id="m"
            )
            await db.commit()
            sent.clear()

            if writer == "create":
                await ModelConfigRepo.create(
                    db,
                    _org(0),
                    name="new",
                    provider="ollama",
                    model_id="m",
                    is_default=True,
                )
            elif writer == "choose":
                await ModelConfigRepo.set_default(db, _org(0), other.id)
            elif writer == "save":
                # PUT /config/model and the CLI: the row, then the choice.
                await ModelConfigRepo.upsert(
                    db, _org(0), name="other", provider="ollama", model_id="m"
                )
                await ModelConfigRepo.set_default(db, _org(0), other.id)
            else:
                await ModelConfigRepo.upsert(
                    db,
                    _org(0),
                    name="other",
                    provider="ollama",
                    model_id="m",
                    is_default=True,
                )
            await db.commit()

            assert await _default_names(db, _org(0)) == [
                "new" if writer == "create" else "other"
            ]
    finally:
        await engine.dispose()

    on_configs = [sql for sql in sent if "model_configs" in sql]
    assert on_configs[0].endswith(LOCK_IN_ID_ORDER), on_configs[0]
    assert any(sql.startswith(("UPDATE", "INSERT")) for sql in on_configs)


class _OnPostgres:
    """A SQLite session that answers as one on PostgreSQL does, where the
    database locks rows."""

    def __init__(self, db) -> None:
        self.db = db

    def get_bind(self):
        return SimpleNamespace(dialect=postgresql.dialect())

    async def execute(self, statement):
        return await self.db.execute(statement)


@pytest.mark.parametrize("dialect", ["postgresql", "sqlite"])
async def test_the_clear_keeps_to_the_locked_configs_where_rows_are_locked(
    tmp_path, monkeypatch, dialect
):
    """A choice of config 2 in a workspace whose four configs are marked
    default (no index), where the lock got configs 1 to 3: config 4 stands
    for one another writer committed after the lock. On PostgreSQL the
    clear updates only the configs it locked, so it waits for no other row.
    SQLite locks no row, so there it clears every config of the workspace
    as it finds them when it writes (the next test shows why)."""
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{(tmp_path / 'clear.db').as_posix()}"
    )
    configs = ModelConfig.__table__
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
            await connection.execute(sa.text(f"DROP INDEX {INDEX}"))
            await connection.execute(
                Organization.__table__.insert().values(
                    id=_org(0), name="Main", slug="main"
                )
            )
            await connection.execute(
                configs.insert(),
                [
                    {
                        "id": _id(n),
                        "org_id": _org(0),
                        "name": f"config-{n}",
                        "provider": "ollama",
                        "model_id": "m",
                        "is_default": True,
                    }
                    for n in (1, 2, 3, 4)
                ],
            )

        async def take_the_turn(db, org_id):
            return [SimpleNamespace(id=_id(n)) for n in (1, 2, 3)]

        monkeypatch.setattr(
            ModelConfigRepo, "_take_default_turn", staticmethod(take_the_turn)
        )
        async with async_sessionmaker(engine)() as db:
            session = _OnPostgres(db) if dialect == "postgresql" else db
            await ModelConfigRepo._clear_defaults(session, _org(0), but=_id(2))
            await db.commit()
            left = await db.scalars(
                sa.select(configs.c.id)
                .where(configs.c.is_default)
                .order_by(configs.c.id)
            )
            left = list(left)
    finally:
        await engine.dispose()

    if dialect == "postgresql":
        assert left == [_id(2), _id(4)]
    else:
        assert left == [_id(2)]


@pytest.mark.parametrize("index", ["dropped", "present"])
async def test_two_writers_on_sqlite_leave_one_default(tmp_path, index):
    """Writer B saves a new config as the default (PUT /config/model of a
    new name) and has not committed. Writer A chooses an existing config
    meanwhile: it reads the workspace's configs before B commits and writes
    after. A's clear must cover the configs as it finds them when it writes.
    Clearing only those it read kept B's default beside A's where the index
    is dropped (a SQLite database created before M1-220's release has
    none), and failed A on the index where it is present."""
    path = (tmp_path / "writers.db").as_posix()
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    a_writes = asyncio.Event()
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
            if index == "dropped":
                await connection.execute(sa.text(f"DROP INDEX {INDEX}"))
        async with factory() as db:
            db.add(Organization(id=_org(0), name="Main", slug="main"))
            await db.flush()
            await ModelConfigRepo.create(
                db,
                _org(0),
                name="old",
                provider="ollama",
                model_id="m",
                is_default=True,
            )
            chosen = await ModelConfigRepo.create(
                db, _org(0), name="chosen", provider="ollama", model_id="m"
            )
            await db.commit()

        async with factory() as b, factory() as a:
            saved = await ModelConfigRepo.upsert(
                b, _org(0), name="saved", provider="ollama", model_id="m"
            )
            await ModelConfigRepo.set_default(b, _org(0), saved.id)
            a_connection = await a.connection()

            @sa.event.listens_for(a_connection.sync_connection, "before_cursor_execute")
            def _a_writes(connection, cursor, statement, *args) -> None:
                if statement.startswith("UPDATE model_configs"):
                    a_writes.set()

            async def choose() -> None:
                await ModelConfigRepo.set_default(a, _org(0), chosen.id)
                await a.commit()

            task = asyncio.create_task(choose())
            # A has read the configs; its first write waits for B's.
            await asyncio.wait_for(a_writes.wait(), 10)
            await b.commit()
            await asyncio.wait_for(task, 10)

        async with factory() as db:
            assert await _default_names(db, _org(0)) == ["chosen"]
    finally:
        await engine.dispose()
