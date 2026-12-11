"""An encrypted value the key rotation does not read fails a test (M1-206).

Every insert and update the suite sends is watched
(``tests/encrypted_writes.py``, registered by ``tests/conftest.py``). Here
undeclared values are written on purpose: a new encrypted column not named
``*_encrypted``, a new ``enc:`` field in an existing JSON column, values of
a listed column in a shape the rotation does not read, and each way a
value reaches a column. Each is caught; once listed in
``ENCRYPTED_COLUMNS`` it passes, and the rotation then rewrites it. The
last test runs pytest on generated files with this suite's hooks, to show
the failure itself.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import pathlib
import subprocess
import sys
import textwrap
import uuid

import pytest
from sqlalchemy import (
    JSON,
    LargeBinary,
    Text,
    TypeDecorator,
    bindparam,
    insert,
    update,
)
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import UserDefinedType

from backend.auth import stored_secrets
from backend.auth.secrets import decrypt_secret, encrypt_secret, key_for_seed
from backend.auth.stored_secrets import EncryptedColumn
from backend.bots.connectors.credentials import ENCRYPTED_PREFIX, plain, seal
from backend.db.models import (
    Base,
    BotConnector,
    IntegrationConnector,
    MCPServer,
    Organization,
)
from tests import encrypted_writes

REPO = pathlib.Path(__file__).resolve().parents[1]

OLD_SEED = "listed-test-old-seed"
NEW_SEED = "listed-test-new-seed"
ORG_ID = uuid.uuid4()


class ScratchBase(DeclarativeBase):
    pass


class Encrypting(TypeDecorator):
    """A column type that encrypts on the way in."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return None if value is None else encrypt_secret(value)


class EncryptingUserType(UserDefinedType):
    """The same, as a type of its own."""

    cache_ok = True

    def get_col_spec(self, **kw):
        return "TEXT"

    def bind_processor(self, dialect):
        def process(value):
            return None if value is None else encrypt_secret(value)

        return process


class ScratchSecret(ScratchBase):
    """A new table whose encrypted column is not named ``*_encrypted``."""

    __tablename__ = "scratch_secrets"

    id: Mapped[int] = mapped_column(primary_key=True)
    api_key: Mapped[str | None] = mapped_column(Text)
    other: Mapped[str | None] = mapped_column(Text)
    doc: Mapped[object | None] = mapped_column(JSON)
    blob: Mapped[bytes | None] = mapped_column(LargeBinary)
    auto: Mapped[str | None] = mapped_column(Encrypting)
    own: Mapped[str | None] = mapped_column(EncryptingUserType)


SCRATCH_TABLE = ScratchSecret.__table__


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

    def test_a_sealed_field_with_more_text_after_it(self, factory):
        write(factory, self.channel({"bot_token": seal("fake-slack") + " old"}))
        assert encrypted_writes.take() == ["bot_connectors.credentials['bot_token']"]

    def test_sealed_values_in_a_list(self, factory):
        write(factory, self.channel({"tokens": ["plain", seal("fake-slack")]}))
        assert encrypted_writes.take() == ["bot_connectors.credentials['tokens'][1]"]

    def test_a_token_as_a_json_key(self, factory):
        write(factory, self.channel({"ok": {seal("fake-slack"): "plain"}}))
        assert encrypted_writes.take() == [
            "bot_connectors.credentials['ok'] (as a key)"
        ]


class TestEveryWayAValueReachesAColumn:
    """Each undeclared, each caught; the listed column passes the same way."""

    def test_a_column_type_that_encrypts_on_the_way_in(self, factory):
        write(factory, ScratchSecret(id=1, auto="fake-plain-in"))
        write(factory, ScratchSecret(id=2, own="fake-plain-in"))
        assert encrypted_writes.take() == [
            "scratch_secrets.auto",
            "scratch_secrets.own",
        ]

    def test_bytes_into_a_binary_column(self, factory):
        token = encrypt_secret("fake-scratch").encode("ascii")
        write(factory, ScratchSecret(id=1, blob=token))
        write(factory, statement=update(ScratchSecret).values(blob=memoryview(token)))
        assert encrypted_writes.take() == ["scratch_secrets.blob"] * 2

    def test_bytes_into_a_text_column(self, factory, monkeypatch):
        token = encrypt_secret("fake-scratch").encode("ascii")
        statement = insert(SCRATCH_TABLE).values(id=1, other=token)
        write(factory, statement=statement)
        assert encrypted_writes.take() == ["scratch_secrets.other"]

    def test_a_json_list(self, factory):
        write(factory, ScratchSecret(id=1, doc=["plain", encrypt_secret("fake")]))
        assert encrypted_writes.take() == ["scratch_secrets.doc[1]"]

    def test_every_row_of_an_executemany(self, factory, monkeypatch):
        rows = [
            {"id": 1, "api_key": "plain", "other": "plain"},
            {"id": 2, "api_key": encrypt_secret("fake"), "other": "plain"},
            {"id": 3, "api_key": "plain", "other": encrypt_secret("fake")},
        ]

        async def work():
            async with factory() as db:
                await db.execute(insert(SCRATCH_TABLE), rows)
                await db.commit()

        listing(monkeypatch, SCRATCH)
        asyncio.run(work())
        assert encrypted_writes.take() == ["scratch_secrets.other"]

    def test_a_multi_row_insert(self, factory, monkeypatch):
        statement = insert(SCRATCH_TABLE).values(
            [
                {"id": 1, "api_key": "plain", "other": "plain"},
                {"id": 2, "api_key": encrypt_secret("fake"), "other": "plain"},
                {"id": 3, "api_key": "plain", "other": encrypt_secret("fake")},
            ]
        )
        listing(monkeypatch, SCRATCH)
        write(factory, statement=statement)
        assert encrypted_writes.take() == ["scratch_secrets.other"]

    def test_an_upsert(self, factory, monkeypatch):
        def upsert(column: str):
            return (
                sqlite_insert(SCRATCH_TABLE)
                .values(id=1, api_key="plain")
                .on_conflict_do_update(
                    index_elements=["id"], set_={column: encrypt_secret("fake")}
                )
            )

        listing(monkeypatch, SCRATCH)
        write(factory, statement=upsert("api_key"))
        write(factory, statement=upsert("other"))
        assert encrypted_writes.take() == ["scratch_secrets.other"]

    @pytest.mark.parametrize("listed_first", [True, False])
    def test_an_upsert_copying_one_value_to_two_columns(
        self, factory, monkeypatch, listed_first
    ):
        """A listed column never hides an unlisted one given the same value."""
        token = encrypt_secret("fake")
        columns = ["api_key", "other"] if listed_first else ["other", "api_key"]
        statement = (
            sqlite_insert(SCRATCH_TABLE)
            .values(id=1)
            .on_conflict_do_update(
                index_elements=["id"], set_={name: token for name in columns}
            )
        )
        listing(monkeypatch, SCRATCH)
        write(factory, ScratchSecret(id=1), statement=statement)
        assert set(encrypted_writes.take()) == {"scratch_secrets.other"}

    @pytest.mark.parametrize(
        "column, kind, place",
        [
            ("doc", "list", "scratch_secrets.doc[0]"),
            ("doc", "tuple", "scratch_secrets.doc[0]"),
            ("blob", "bytearray", "scratch_secrets.blob"),
            ("blob", "memoryview", "scratch_secrets.blob"),
        ],
    )
    def test_an_upsert_of_other_kinds_of_value(self, factory, column, kind, place):
        token = encrypt_secret("fake")
        given = {
            "list": [token],
            "tuple": (token,),
            "bytearray": bytearray(token.encode("ascii")),
            "memoryview": memoryview(token.encode("ascii")),
        }[kind]
        statement = (
            sqlite_insert(SCRATCH_TABLE)
            .values(id=1)
            .on_conflict_do_update(index_elements=["id"], set_={column: given})
        )
        write(factory, ScratchSecret(id=1), statement=statement)
        assert set(encrypted_writes.take()) == {place}

    def test_ordered_values_with_a_named_parameter(self, factory):
        statement = update(SCRATCH_TABLE).ordered_values(
            (SCRATCH_TABLE.c.other, bindparam("given"))
        )

        async def work():
            async with factory() as db:
                await db.execute(statement, {"given": encrypt_secret("fake")})
                await db.commit()

        write(factory, ScratchSecret(id=1))
        asyncio.run(work())
        assert encrypted_writes.take() == ["scratch_secrets.other"]

    def test_a_value_only_compared_is_not_a_write(self, factory):
        statement = (
            update(ScratchSecret)
            .where(ScratchSecret.other == encrypt_secret("fake"))
            .values(other="plain")
        )
        write(factory, ScratchSecret(id=1), statement=statement)
        assert encrypted_writes.take() == []

    def test_a_token_without_padding_followed_by_more_text(self, factory):
        token = encrypt_secret("x" * 40)  # 105 bytes: no padding
        assert not token.endswith("=")
        write(factory, ScratchSecret(id=1, other=f"{token}_row42"))
        assert encrypted_writes.take() == ["scratch_secrets.other"]

    def test_a_column_of_values_stored_as_entered(self, factory):
        """Read by the rotation as entered, whatever they look like."""
        server = MCPServer(
            org_id=ORG_ID,
            name="remote",
            transport="http",
            url="https://mcp.example.test/mcp",
            is_active=True,
        )
        server.token_as_entered = encrypt_secret("fake-as-entered")
        write(factory, server)
        assert encrypted_writes.take() == []


def _encoded(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii")


class TestWhatIsNotATokenIsLeftAlone:
    def test_plain_and_lookalike_values(self, factory):
        lookalike = "gAAAA" + "x" * 120  # the form's start, not base64
        # Base64 of the right start, at a length no token has.
        wrong_length = _encoded(b"\x80" + bytes(79))
        assert wrong_length.startswith("gAAAA")
        write(
            factory,
            ScratchSecret(id=1, api_key="fake-plain-value"),
            ScratchSecret(id=2, api_key=lookalike),
            ScratchSecret(id=3, api_key="enc:" + lookalike),
            ScratchSecret(id=4, other=wrong_length),
            ScratchSecret(id=5, doc=[wrong_length, {"k": "enc:" + wrong_length}]),
        )
        assert encrypted_writes.take() == []

    def test_the_form(self):
        """The version byte and the lengths a token can have."""
        assert encrypted_writes._is_token(_encoded(b"\x80" + bytes(88)))
        assert not encrypted_writes._is_token(_encoded(b"\x81" + bytes(88)))
        assert not encrypted_writes._is_token(_encoded(b"\x80" + bytes(89)))
        assert not encrypted_writes._is_token(_encoded(b"\x80" + bytes(40)))
        assert encrypted_writes.SEALED_PREFIX == ENCRYPTED_PREFIX


class TestTheMessage:
    def test_names_each_place_and_what_to_update(self, factory):
        token = encrypt_secret("fake-scratch")
        write(factory, ScratchSecret(id=1, api_key=token, doc={"k": token}))
        missed = encrypted_writes.take()
        message = encrypted_writes.report(missed)
        assert "scratch_secrets.api_key, scratch_secrets.doc['k']" in message
        assert "ENCRYPTED_COLUMNS" in message
        assert "tests/test_rotate_secrets.py" in message
        assert token not in message


# A test run of its own, with this suite's conftest hooks: what makes a
# test fail, in which order files run, and who is blamed for a teardown.
HELPERS = """
    import pathlib

    from cryptography.fernet import Fernet
    from sqlalchemy import Column, Integer, MetaData, Table, Text, create_engine
    from sqlalchemy import insert

    TOKEN = Fernet(Fernet.generate_key()).encrypt(b"fake-meta-secret").decode()
    pathlib.Path("token.txt").write_text(TOKEN)
    metadata = MetaData()
    UNLISTED = Table(
        "meta_unlisted", metadata,
        Column("id", Integer, primary_key=True), Column("note", Text),
    )
    # Named as a listed table and column: where the rotation reads.
    LISTED = Table(
        "org_voice_settings", metadata,
        Column("id", Integer, primary_key=True),
        Column("auth_token_encrypted", Text),
    )


    def write(table, **values):
        engine = create_engine("sqlite://")
        metadata.create_all(engine)
        with engine.begin() as conn:
            conn.execute(insert(table).values(**values))
        engine.dispose()
"""
META_TESTS = {
    "test_0_setup_write.py": """
        import pytest
        from _meta import UNLISTED, TOKEN, write

        @pytest.fixture(scope="module")
        def at_setup():
            write(UNLISTED, note=TOKEN)

        def test_first_file(at_setup):
            pass
    """,
    "test_1_teardown_write.py": """
        import pytest
        from _meta import UNLISTED, TOKEN, write

        @pytest.fixture(scope="module")
        def at_teardown():
            yield
            write(UNLISTED, note=TOKEN)

        def test_uses_it(at_teardown):
            pass
    """,
    "test_2_writes.py": """
        from _meta import LISTED, UNLISTED, TOKEN, write

        def test_innocent():
            pass

        def test_unlisted():
            write(UNLISTED, note=TOKEN)

        def test_listed():
            write(LISTED, auth_token_encrypted=TOKEN)
    """,
    "test_3_xfail.py": """
        import pytest
        from _meta import UNLISTED, TOKEN, write

        @pytest.mark.xfail(reason="fails on purpose")
        def test_xfail_that_writes():
            write(UNLISTED, note=TOKEN)
            assert False

        @pytest.mark.xfail(strict=True, reason="passes on purpose")
        def test_strict_xpass_that_writes():
            write(UNLISTED, note=TOKEN)
    """,
}
# A plugin writing after the last test's teardown.
LATE_PLUGIN = """
    import pytest
    from _meta import UNLISTED, TOKEN, write

    @pytest.hookimpl(tryfirst=True)
    def pytest_sessionfinish(session):
        write(UNLISTED, note=TOKEN)
"""


def _run_pytest(path: pathlib.Path, *args: str) -> tuple[int, str]:
    env = {**os.environ, "PYTHONPATH": str(REPO)}
    env.pop("PYTEST_ADDOPTS", None)
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-rA"]
        + ["--rootdir", str(path), *args],
        cwd=path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    return run.returncode, run.stdout + run.stderr


class TestATestThatWritesOneFails:
    @pytest.fixture
    def run_dir(self, tmp_path):
        (tmp_path / "_meta.py").write_text(textwrap.dedent(HELPERS))
        (tmp_path / "_late.py").write_text(textwrap.dedent(LATE_PLUGIN))
        (tmp_path / "conftest.py").write_text(
            "from tests.conftest import (  # noqa: F401\n"
            "    pytest_runtest_makereport,\n"
            "    pytest_runtest_teardown,\n"
            "    pytest_sessionfinish,\n"
            ")\n"
        )
        for name, body in META_TESTS.items():
            (tmp_path / name).write_text(textwrap.dedent(body))
        return tmp_path

    def no_token_in(self, run_dir, output):
        token = (run_dir / "token.txt").read_text()
        assert token.startswith("gAAAA")
        assert token not in output

    def test_in_a_run_of_its_own(self, run_dir):
        code, output = _run_pytest(run_dir, *sorted(META_TESTS))
        assert code == 1, output
        errors = {
            line.split()[1] for line in output.splitlines() if line.startswith("ERROR ")
        }
        assert errors == {
            "test_0_setup_write.py::test_first_file",
            "test_1_teardown_write.py::test_uses_it",
            "test_2_writes.py::test_unlisted",
            # Marked xfail: the check's failure is not taken as expected.
            "test_3_xfail.py::test_xfail_that_writes",
            "test_3_xfail.py::test_strict_xpass_that_writes",
        }, output
        for passed in ("test_innocent", "test_listed"):
            assert f"PASSED test_2_writes.py::{passed}" in output, output
        assert "meta_unlisted.note" in output
        assert "org_voice_settings" not in output
        self.no_token_in(run_dir, output)

    def test_a_write_after_the_last_teardown_fails_the_session(self, run_dir):
        code, output = _run_pytest(
            run_dir, "-p", "_late", "test_2_writes.py::test_innocent"
        )
        assert code == 1, output
        assert "1 passed" in output, output
        assert "was written to meta_unlisted.note" in output, output
        self.no_token_in(run_dir, output)
