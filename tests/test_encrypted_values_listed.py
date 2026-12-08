"""An encrypted value the key rotation does not read fails a test (M1-206).

Every write the suite sends is watched (``tests/encrypted_writes.py``, run
for every test by ``tests/conftest.py``). Here undeclared values are
written on purpose: a new encrypted column not named ``*_encrypted``, a new
``enc:`` field in an existing JSON column, and values of a listed column in
a shape the rotation does not read. Each is caught; once listed in
``ENCRYPTED_COLUMNS`` it passes, and the rotation then rewrites it.
"""

from __future__ import annotations

import asyncio
import json
import uuid

import pytest
from sqlalchemy import Text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from backend.auth import stored_secrets
from backend.auth.secrets import decrypt_secret, encrypt_secret, key_for_seed
from backend.auth.stored_secrets import EncryptedColumn
from backend.bots.connectors.credentials import plain, seal
from backend.db.models import Base, BotConnector, IntegrationConnector, Organization
from tests import encrypted_writes

OLD_SEED = "listed-test-old-seed"
NEW_SEED = "listed-test-new-seed"
ORG_ID = uuid.uuid4()


class ScratchBase(DeclarativeBase):
    pass


class ScratchSecret(ScratchBase):
    """A new table whose encrypted column is not named ``*_encrypted``."""

    __tablename__ = "scratch_secrets"

    id: Mapped[int] = mapped_column(primary_key=True)
    api_key: Mapped[str | None] = mapped_column(Text)


SCRATCH = EncryptedColumn(ScratchSecret, "api_key", "scratch secret")
CONNECTOR_CONFIG = EncryptedColumn(
    IntegrationConnector,
    "config",
    "connector",
    name=IntegrationConnector.name,
    sealed=True,
)


@pytest.fixture(autouse=True)
def old_key(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # no .env from the working directory
    monkeypatch.setattr("backend.config_loader._ENV_PATH_OVERRIDE", None)
    monkeypatch.delenv("OPSMENDER_JWT_SECRET", raising=False)
    monkeypatch.setenv("OPSMENDER_SECRET_KEY", OLD_SEED)


@pytest.fixture
def factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'listed.db'}")

    async def create():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await conn.run_sync(ScratchBase.metadata.create_all)
        async with async_sessionmaker(engine)() as db:
            db.add(Organization(id=ORG_ID, name="Listed", slug="listed"))
            await db.commit()

    asyncio.run(create())
    yield async_sessionmaker(engine, expire_on_commit=False)
    asyncio.run(engine.dispose())


def listing(monkeypatch, *entries):
    monkeypatch.setattr(
        stored_secrets,
        "ENCRYPTED_COLUMNS",
        (*stored_secrets.ENCRYPTED_COLUMNS, *entries),
    )


def write(factory, *rows, statement=None):
    async def work():
        async with factory() as db:
            db.add_all(rows)
            if statement is not None:
                await db.flush()
                await db.execute(statement)
            await db.commit()

    asyncio.run(work())


def connector(name: str, config: dict) -> IntegrationConnector:
    return IntegrationConnector(
        org_id=ORG_ID,
        kind="jenkins",
        name=name,
        base_url="https://jenkins.example.test",
        auth_type="pat",
        auth_encrypted=encrypt_secret('{"api_token":"fake-connector-token"}'),
        config=config,
        is_enabled=True,
        status="configured",
    )


class TestANewEncryptedColumn:
    def test_is_caught_until_it_is_listed(self, factory, monkeypatch):
        write(factory, ScratchSecret(id=1, api_key=encrypt_secret("fake-scratch")))
        assert encrypted_writes.take() == ["scratch_secrets.api_key"]

        listing(monkeypatch, SCRATCH)
        write(factory, ScratchSecret(id=2, api_key=encrypt_secret("fake-scratch")))
        assert encrypted_writes.take() == []

    def test_a_core_update_is_caught_too(self, factory, monkeypatch):
        statement = update(ScratchSecret).values(api_key=encrypt_secret("fake"))
        write(factory, ScratchSecret(id=1), statement=statement)
        assert encrypted_writes.take() == ["scratch_secrets.api_key"]

        listing(monkeypatch, SCRATCH)
        write(factory, ScratchSecret(id=2), statement=statement)
        assert encrypted_writes.take() == []

    def test_once_listed_the_rotation_rewrites_it(self, factory, monkeypatch):
        listing(monkeypatch, SCRATCH)
        write(factory, ScratchSecret(id=1, api_key=encrypt_secret("fake-scratch")))
        monkeypatch.setenv("OPSMENDER_SECRET_KEY", NEW_SEED)

        counts = asyncio.run(stored_secrets.rotate(factory, key_for_seed(OLD_SEED)))

        assert counts["scratch_secrets"].rewritten == 1
        stored = asyncio.run(_scratch_value(factory))
        assert decrypt_secret(stored) == "fake-scratch"
        assert encrypted_writes.take() == []


async def _scratch_value(factory):
    async with factory() as db:
        return (await db.get(ScratchSecret, 1)).api_key


class TestANewSealedFieldInAJSONColumn:
    CONFIG = {"webhook_secret": None, "folder": "ops"}

    def config(self):
        return {**self.CONFIG, "webhook_secret": seal("fake-webhook-secret")}

    def test_is_caught_until_its_column_is_listed(self, factory, monkeypatch):
        write(factory, connector("Jenkins", self.config()))
        assert encrypted_writes.take() == [
            "integration_connectors.config['webhook_secret']"
        ]

        listing(monkeypatch, CONNECTOR_CONFIG)
        write(factory, connector("Jenkins 2", self.config()))
        assert encrypted_writes.take() == []

    def test_once_listed_the_rotation_rewrites_it(self, factory, monkeypatch):
        listing(monkeypatch, CONNECTOR_CONFIG)
        write(factory, connector("Jenkins", self.config()))
        monkeypatch.setenv("OPSMENDER_SECRET_KEY", NEW_SEED)

        counts = asyncio.run(stored_secrets.rotate(factory, key_for_seed(OLD_SEED)))

        # The connector's credentials and the new field; "folder" is plain.
        assert counts["integration_connectors"].rewritten == 2
        assert counts["integration_connectors"].skipped == 1
        config = asyncio.run(_connector_config(factory))
        assert plain(config["webhook_secret"]) == "fake-webhook-secret"
        assert encrypted_writes.take() == []


async def _connector_config(factory):
    from sqlalchemy import select

    async with factory() as db:
        return (await db.execute(select(IntegrationConnector.config))).scalar_one()


class TestAListedColumnInAShapeTheRotationDoesNotRead:
    """Listed, but the rotation would still skip the value."""

    def channel(self, credentials: dict) -> BotConnector:
        return BotConnector(
            org_id=ORG_ID,
            name=f"Slack {uuid.uuid4()}",
            platform="slack",
            credentials=credentials,
            allowed_capabilities=[],
        )

    def test_a_sealed_value_below_the_top_level(self, factory):
        nested = {"outer": {"inner": seal("fake-slack-token")}}
        write(factory, self.channel(nested))
        assert encrypted_writes.take() == [
            "bot_connectors.credentials['outer']['inner']"
        ]

    def test_a_field_encrypted_without_the_enc_prefix(self, factory):
        write(factory, self.channel({"bot_token": encrypt_secret("fake-slack-token")}))
        assert encrypted_writes.take() == ["bot_connectors.credentials['bot_token']"]

    def test_a_top_level_sealed_field_is_read(self, factory):
        write(factory, self.channel({"bot_token": seal("fake-slack-token")}))
        assert encrypted_writes.take() == []

    def test_a_token_inside_a_longer_text(self, factory, monkeypatch):
        listing(monkeypatch, SCRATCH)
        text = json.dumps({"api_key": encrypt_secret("fake-scratch")})
        write(factory, ScratchSecret(id=1, api_key=text))
        assert encrypted_writes.take() == ["scratch_secrets.api_key"]

    def test_a_sealed_value_in_a_column_of_one_token(self, factory, monkeypatch):
        listing(monkeypatch, SCRATCH)
        write(factory, ScratchSecret(id=1, api_key=seal("fake-scratch")))
        assert encrypted_writes.take() == ["scratch_secrets.api_key"]


class TestWhatIsNotATokenIsLeftAlone:
    def test_plain_and_lookalike_values(self, factory):
        lookalike = "gAAAA" + "x" * 120  # the form's start, not a token
        write(
            factory,
            ScratchSecret(id=1, api_key="fake-plain-value"),
            ScratchSecret(id=2, api_key=lookalike),
            ScratchSecret(id=3, api_key="enc:" + lookalike),
        )
        assert encrypted_writes.take() == []
