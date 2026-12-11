"""``opsmender rotate-secrets`` (M1-197, FW-23): every stored secret is
re-encrypted from the old key to the current one in one transaction, a value
neither key opens fails the run with nothing changed, and no key or secret
is ever printed.

Values are written through the product's own writers under the old key and
read back through its own readers under the new one. The guards at the end
fail when an encrypted column or an encrypting call site is added without
teaching the rotation about it; beyond them, every test fails that writes an
encrypted value where the rotation does not read it (M1-206,
``tests/encrypted_writes.py``).
"""

from __future__ import annotations

import ast
import asyncio
import json
import pathlib
import uuid

import pyotp
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.db.models import Base
from cli.opsmender import main

OLD_SEED = "rotation-test-old-seed"
NEW_SEED = "rotation-test-new-seed"
OTHER_SEED = "rotation-test-unrelated-seed"
OLD_VAR = "OLD_OPSMENDER_SECRET_KEY"

PLAINTEXTS = {
    "connector": "fake-connector-token",
    "bot_token": "fake-slack-bot-token",
    "signing_secret": "fake-slack-signing-secret",
    "telegram": "fake-plain-telegram-token",
    "sso": "fake-sso-client-secret",
    "mcp_token": "fake-mcp-server-token",
    "mcp_env": "fake-mcp-environment-value",
    "access": "fake-mcp-access-token",
    "refresh": "fake-mcp-refresh-token",
    "mcp_client": "fake-mcp-client-secret",
    "smtp": "fake-smtp-password",
    "voice": "fake-voice-auth-token",
}

# Every stored encrypted value, by table, primary key column and column.
# The inventory guard below holds the command's own list to this one.
COLUMNS = [
    ("integration_connectors", "id", "auth_encrypted"),
    ("bot_connectors", "id", "credentials"),
    ("org_sso_configs", "id", "client_secret_encrypted"),
    ("user_mfa", "user_id", "totp_secret_encrypted"),
    ("mcp_servers", "id", "token_encrypted"),
    ("mcp_servers", "id", "env_vars_encrypted"),
    ("mcp_server_oauth_tokens", "id", "access_token_encrypted"),
    ("mcp_server_oauth_tokens", "id", "refresh_token_encrypted"),
    ("mcp_server_oauth_tokens", "id", "client_secret_encrypted"),
    ("org_email_settings", "id", "password_encrypted"),
    ("org_voice_settings", "id", "auth_token_encrypted"),
]


@pytest.fixture(autouse=True)
def _no_env_file_override(monkeypatch):
    """Each test starts, and leaves, with no ``--config`` env file set."""
    monkeypatch.setattr("backend.config_loader._ENV_PATH_OVERRIDE", None)


# Next to the Slack channel's sealed values: an empty one and a plain one,
# which the rotation must keep as they are.
SLACK_OTHERS = {"app_token_env": "", "team_id": "T0FAKETEAM"}


@pytest.fixture
def keys(monkeypatch):
    """Start under the old key; ``use_new`` switches to the new key and puts
    the old one in OLD_VAR, as an operator would."""
    monkeypatch.delenv("OPSMENDER_JWT_SECRET", raising=False)
    monkeypatch.delenv(OLD_VAR, raising=False)
    monkeypatch.setenv("OPSMENDER_SECRET_KEY", OLD_SEED)

    class Keys:
        @staticmethod
        def use(seed: str) -> None:
            monkeypatch.setenv("OPSMENDER_SECRET_KEY", seed)

        @staticmethod
        def use_new() -> None:
            monkeypatch.setenv("OPSMENDER_SECRET_KEY", NEW_SEED)
            monkeypatch.setenv(OLD_VAR, OLD_SEED)

    return Keys


@pytest.fixture
def db_url(tmp_path, monkeypatch):
    url = f"sqlite+aiosqlite:///{tmp_path / 'rotate.db'}"
    monkeypatch.setenv("OPSMENDER_DATABASE_URL", url)

    async def create():
        engine = create_async_engine(url)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await engine.dispose()

    asyncio.run(create())
    return url


@pytest.fixture
def env_file(tmp_path, db_url):
    path = tmp_path / ".env"
    path.write_text(
        f"OPSMENDER_DATABASE_URL={db_url}\n"
        "OPSMENDER_TIER=2\n"
        f"OPSMENDER_AUDIT_LOG={tmp_path / 'audit.jsonl'}\n"
    )
    return str(path)


async def _with_db(url, work):
    engine = create_async_engine(url)
    try:
        return await work(async_sessionmaker(engine, expire_on_commit=False))
    finally:
        await engine.dispose()


def _run(url, work):
    return asyncio.run(_with_db(url, work))


async def _write_every_secret(factory) -> dict:
    """One value through every writer the product has, under the current
    key. Returns what the readers need to find them again."""
    from backend.api.routes import mfa, organizations, voice_settings
    from backend.api.schemas import (
        OrgEmailSettingsUpsert,
        OrgSSOConfigCreate,
        VoiceSettingsUpdate,
    )
    from backend.bots.connectors.credentials import seal_credentials
    from backend.db.models import BotConnector, Organization, User
    from backend.db.repos import (
        IntegrationConnectorRepo,
        MCPServerOAuthTokenRepo,
        MCPServerRepo,
    )

    org_id = uuid.uuid4()
    user_id = uuid.uuid4()
    async with factory() as db:
        db.add(Organization(id=org_id, name="Rotation", slug="rotation"))
        db.add(
            User(
                id=user_id,
                email="rotation@example.test",
                password_hash="not-a-real-hash",
                auth_source="local",
                role="admin",
            )
        )
        await db.flush()
        connector = await IntegrationConnectorRepo.create(
            db,
            org_id,
            kind="jenkins",
            name="Jenkins",
            base_url="https://jenkins.example.test",
            auth_type="pat",
            auth={"username": "ops", "api_token": PLAINTEXTS["connector"]},
            config={},
            is_enabled=True,
        )
        db.add(
            BotConnector(
                org_id=org_id,
                name="Slack",
                platform="slack",
                credentials={
                    **seal_credentials(
                        "slack",
                        {
                            "bot_token": PLAINTEXTS["bot_token"],
                            "signing_secret": PLAINTEXTS["signing_secret"],
                        },
                    ),
                    **SLACK_OTHERS,
                },
                allowed_capabilities=[],
            )
        )
        db.add(
            BotConnector(
                org_id=org_id,
                name="Telegram",
                platform="telegram",
                credentials=seal_credentials(
                    "telegram", {"bot_token": PLAINTEXTS["telegram"]}
                ),
                allowed_capabilities=[],
            )
        )
        server = await MCPServerRepo.create(
            db,
            org_id,
            name="remote",
            transport="http",
            url="https://mcp.example.test/mcp",
            token=PLAINTEXTS["mcp_token"],
            env_vars={"API_KEY": PLAINTEXTS["mcp_env"]},
            is_active=True,
        )
        await MCPServerOAuthTokenRepo.upsert(
            db,
            org_id,
            mcp_server_id=server.id,
            access_token=PLAINTEXTS["access"],
            refresh_token=PLAINTEXTS["refresh"],
            expires_at=None,
            client_id="fake-client-id",
            client_secret=PLAINTEXTS["mcp_client"],
        )
        await db.commit()
        connector_id, server_id = connector.id, server.id

    async with factory() as db:
        await organizations.upsert_organization_sso(
            org_id,
            OrgSSOConfigCreate(
                discovery_url="https://idp.example.test/.well-known/openid-configuration",
                client_id="fake-client-id",
                client_secret=PLAINTEXTS["sso"],
            ),
            db,
        )
    async with factory() as db:
        await organizations.upsert_email_settings(
            org_id,
            OrgEmailSettingsUpsert(
                host="smtp.example.test",
                from_address="ops@example.test",
                password=PLAINTEXTS["smtp"],
            ),
            db,
        )
    async with factory() as db:
        user = await db.get(User, user_id)
        await voice_settings.put_voice_settings(
            VoiceSettingsUpdate(
                account_sid="ACfake",
                auth_token=PLAINTEXTS["voice"],
                sms_from_number="+15550000000",
            ),
            db=db,
            org_id=org_id,
            user=user,
        )
    async with factory() as db:
        user = await db.get(User, user_id)
        setup = await mfa.setup_mfa(user=user, _org_id=org_id, db=db)

    return {
        "org_id": org_id,
        "user_id": user_id,
        "connector_id": connector_id,
        "server_id": server_id,
        "totp_secret": setup.secret,
    }


async def _read_every_secret(factory, ids: dict) -> dict:
    """Each value back through the reader the product uses for it."""
    from sqlalchemy import select

    from backend.api.routes.mfa import _verify_factor
    from backend.api.routes.sso import _resolve_active_sso
    from backend.bots.connectors.credentials import plain
    from backend.db.models import BotConnector, IntegrationConnector, UserMFA
    from backend.db.repos import IntegrationConnectorRepo, MCPServerOAuthTokenRepo
    from backend.mcp.pool import MCPServerPool
    from backend.paging.voice_settings import resolve_voice_settings
    from backend.reports.email import resolve_email_settings

    # As an AI session or Test connects: the pool's runtime configuration.
    mcp = await MCPServerPool(factory).get_server(ids["org_id"], "remote")
    async with factory() as db:
        connector = await db.get(IntegrationConnector, ids["connector_id"])
        channels = {
            row.name: row.credentials
            for row in (await db.execute(select(BotConnector))).scalars()
        }
        _, sso, _ = await _resolve_active_sso(db, "rotation")
        tokens = await MCPServerOAuthTokenRepo.get_for_server(
            db, ids["org_id"], ids["server_id"]
        )
        access, refresh = await MCPServerOAuthTokenRepo.read_plaintext(tokens)
        _, client_secret = await MCPServerOAuthTokenRepo.read_client_credentials(tokens)
        email = await resolve_email_settings(db, ids["org_id"])
        voice = await resolve_voice_settings(db, ids["org_id"], env={})
        factor = await db.get(UserMFA, ids["user_id"])
        totp_ok = await _verify_factor(
            db,
            factor,
            totp_code=pyotp.TOTP(ids["totp_secret"]).now(),
            recovery_code=None,
        )
        return {
            "connector": IntegrationConnectorRepo.decrypt_auth(connector)["api_token"],
            "bot_token": plain(channels["Slack"]["bot_token"]),
            "signing_secret": plain(channels["Slack"]["signing_secret"]),
            "telegram": channels["Telegram"]["bot_token"],
            "slack_fields": sorted(channels["Slack"]),
            "slack_others": {key: channels["Slack"][key] for key in SLACK_OTHERS},
            "sso": sso.client_secret,
            "mcp_token": mcp.token,
            "mcp_env": mcp.env["API_KEY"],
            "access": access,
            "refresh": refresh,
            "mcp_client": client_secret,
            "smtp": email.password,
            "voice": voice.auth_token,
            "totp": totp_ok,
        }


async def _snapshot(factory) -> dict:
    """Every stored encrypted value as it is in the database."""
    out = {}
    async with factory() as db:
        for table, key, column in COLUMNS:
            rows = await db.execute(text(f"SELECT {key}, {column} FROM {table}"))
            for row_id, value in rows:
                out[(table, str(uuid.UUID(str(row_id))), column)] = value
    return out


def _rotate(env_file, *extra) -> int:
    with pytest.raises(SystemExit) as exc:
        main(["--config", env_file, "rotate-secrets", "--old-key-env", OLD_VAR, *extra])
    return exc.value.code


def _no_secret_in(output: str) -> None:
    for secret in (OLD_SEED, NEW_SEED, OTHER_SEED, *PLAINTEXTS.values()):
        assert secret not in output


EXPECTED_LINES = [
    "  integration_connectors: 1 rewritten, 0 already current, 0 skipped",
    "  bot_connectors: 2 rewritten, 0 already current, 3 skipped",
    "  org_sso_configs: 1 rewritten, 0 already current, 0 skipped",
    "  user_mfa: 1 rewritten, 0 already current, 0 skipped",
    "  mcp_servers: 2 rewritten, 0 already current, 0 skipped",
    "  mcp_server_oauth_tokens: 3 rewritten, 0 already current, 0 skipped",
    "  org_email_settings: 1 rewritten, 0 already current, 0 skipped",
    "  org_voice_settings: 1 rewritten, 0 already current, 0 skipped",
]


class TestRotation:
    def test_every_secret_reads_with_the_new_key_after_a_rotation(
        self, keys, db_url, env_file, capsys
    ):
        from backend import doctor

        ids = _run(db_url, _write_every_secret)
        before = _run(db_url, _snapshot)
        # The inventory test below holds COLUMNS to the command's list; here
        # every one of them holds a value written by a real writer.
        assert {(t, c) for t, _, c in before} == {(t, c) for t, _, c in COLUMNS}
        assert all(before.values())

        keys.use_new()
        (unreadable,) = _run(db_url, doctor.check_stored_credentials)
        assert unreadable.status == "warn"

        assert _rotate(env_file) == 0
        out, err = capsys.readouterr()
        for line in EXPECTED_LINES:
            assert line in out.splitlines()
        assert "Rewrote 12 values in one transaction" in out
        assert "OPSMENDER_SECRET_KEY" in out and OLD_VAR in out
        _no_secret_in(out + err)

        after = _run(db_url, _snapshot)
        assert set(after) == set(before)
        unchanged = [key for key in after if after[key] == before[key]]
        # Only the Telegram channel's plain value: not touched, not sealed.
        assert [json.loads(after[key]) for key in unchanged] == [
            {"bot_token": PLAINTEXTS["telegram"]}
        ]

        read = _run(db_url, lambda f: _read_every_secret(f, ids))
        assert read.pop("totp") is True
        # Every field of the Slack channel survives: the sealed ones read
        # back to the same text, the empty and the plain one are unchanged.
        assert read.pop("slack_fields") == sorted(
            ["bot_token", "signing_secret", *SLACK_OTHERS]
        )
        assert read.pop("slack_others") == SLACK_OTHERS
        assert read == PLAINTEXTS

        (result,) = _run(db_url, doctor.check_stored_credentials)
        assert result.status == "ok", result.detail
        assert result.detail == "12 stored secrets checked; all can be read."

        keys.use(OLD_SEED)
        (stale,) = _run(db_url, doctor.check_stored_credentials)
        assert stale.status == "warn", "the old key no longer opens them"

    def test_a_rewritten_row_keeps_its_change_time(self, keys, db_url, env_file):
        """Re-encrypting is not an edit by anyone."""

        async def change_times(factory):
            async with factory() as db:
                return {
                    table: sorted(
                        str(value)
                        for (value,) in await db.execute(
                            text(f"SELECT updated_at FROM {table}")
                        )
                    )
                    for table in (
                        "integration_connectors",
                        "bot_connectors",
                        "org_sso_configs",
                        "user_mfa",
                        "org_email_settings",
                        "org_voice_settings",
                    )
                }

        _run(db_url, _write_every_secret)
        before = _run(db_url, change_times)
        keys.use_new()
        assert _rotate(env_file) == 0
        assert _run(db_url, change_times) == before

    def test_a_second_run_rewrites_nothing(self, keys, db_url, env_file, capsys):
        _run(db_url, _write_every_secret)
        keys.use_new()
        assert _rotate(env_file) == 0
        first = _run(db_url, _snapshot)
        capsys.readouterr()

        assert _rotate(env_file) == 0
        out, _ = capsys.readouterr()
        assert "  user_mfa: 0 rewritten, 1 already current, 0 skipped" in out
        assert (
            "  mcp_server_oauth_tokens: 0 rewritten, 3 already current, 0 skipped"
        ) in out
        assert "Rewrote 0 values in one transaction" in out
        assert _run(db_url, _snapshot) == first

    def test_a_value_already_entered_under_the_new_key_is_left_alone(
        self, keys, db_url, env_file, capsys
    ):
        """After a partial manual recovery: the re-entered value is current."""
        from backend.api.routes import organizations
        from backend.api.schemas import OrgEmailSettingsUpsert

        ids = _run(db_url, _write_every_secret)
        keys.use_new()

        async def re_enter(factory):
            async with factory() as db:
                await organizations.upsert_email_settings(
                    ids["org_id"],
                    OrgEmailSettingsUpsert(
                        host="smtp.example.test",
                        from_address="ops@example.test",
                        password="fake-re-entered-password",
                    ),
                    db,
                )

        _run(db_url, re_enter)
        before = _run(db_url, _snapshot)
        assert _rotate(env_file) == 0
        out, _ = capsys.readouterr()
        assert "  org_email_settings: 0 rewritten, 1 already current, 0 skipped" in out
        after = _run(db_url, _snapshot)
        email = [key for key in after if key[0] == "org_email_settings"]
        assert [after[k] for k in email] == [before[k] for k in email]

    def test_empty_and_missing_values_are_skipped(self, keys, db_url, env_file, capsys):
        from backend.api.routes import organizations
        from backend.api.schemas import OrgEmailSettingsUpsert
        from backend.db.repos import MCPServerOAuthTokenRepo

        ids = _run(db_url, _write_every_secret)

        async def clear(factory):
            async with factory() as db:
                await organizations.upsert_email_settings(
                    ids["org_id"],
                    OrgEmailSettingsUpsert(
                        host="smtp.example.test",
                        from_address="ops@example.test",
                        clear_password=True,
                    ),
                    db,
                )
            async with factory() as db:
                await MCPServerOAuthTokenRepo.upsert(
                    db,
                    ids["org_id"],
                    mcp_server_id=ids["server_id"],
                    access_token=PLAINTEXTS["access"],
                    refresh_token=None,
                    expires_at=None,
                )
                await db.commit()

        _run(db_url, clear)
        keys.use_new()
        assert _rotate(env_file) == 0
        out, _ = capsys.readouterr()
        assert "  org_email_settings: 0 rewritten, 0 already current, 1 skipped" in out
        assert (
            "  mcp_server_oauth_tokens: 1 rewritten, 0 already current, 2 skipped"
        ) in out

    def test_json_output(self, keys, db_url, env_file, capsys):
        _run(db_url, _write_every_secret)
        keys.use_new()
        assert _rotate(env_file, "--json") == 0
        out, err = capsys.readouterr()
        report = json.loads(out)
        assert report["dry_run"] is False
        assert report["rewritten"] == 12
        assert report["already_current"] == 0
        assert report["skipped"] == 3
        assert report["tables"]["mcp_server_oauth_tokens"] == {
            "rewritten": 3,
            "already_current": 0,
            "skipped": 0,
        }
        assert list(report["tables"]) == list(dict.fromkeys(t for t, _, _ in COLUMNS))
        _no_secret_in(out + err)


class TestDryRun:
    def test_counts_as_a_run_would_and_writes_nothing(
        self, keys, db_url, env_file, capsys
    ):
        _run(db_url, _write_every_secret)
        before = _run(db_url, _snapshot)
        keys.use_new()

        assert _rotate(env_file, "--dry-run") == 0
        out, err = capsys.readouterr()
        for line in EXPECTED_LINES:
            assert line in out.splitlines()
        assert "Dry run: 12 values would be rewritten; nothing was written" in out
        _no_secret_in(out + err)
        assert _run(db_url, _snapshot) == before

    def test_fails_on_a_value_neither_key_opens(self, keys, db_url, env_file, capsys):
        _run(db_url, _write_every_secret)
        _run(db_url, _plant_a_value_under_another_key)
        before = _run(db_url, _snapshot)
        keys.use_new()
        assert _rotate(env_file, "--dry-run") == 1
        _, err = capsys.readouterr()
        assert "org_voice_settings" in err
        assert _run(db_url, _snapshot) == before


async def _plant_a_value_under_another_key(factory):
    """The voice token, last in the order, sealed under a third key."""
    from cryptography.fernet import Fernet
    from sqlalchemy import update

    from backend.auth.secrets import key_for_seed
    from backend.db.models import OrgVoiceSettings

    token = Fernet(key_for_seed(OTHER_SEED)).encrypt(b"fake-lost-token").decode()
    async with factory() as db:
        await db.execute(update(OrgVoiceSettings).values(auth_token_encrypted=token))
        await db.commit()


class TestAllOrNothing:
    def test_a_value_neither_key_opens_fails_the_run_with_nothing_changed(
        self, keys, db_url, env_file, capsys
    ):
        _run(db_url, _write_every_secret)
        _run(db_url, _plant_a_value_under_another_key)
        before = _run(db_url, _snapshot)
        (voice_id,) = [k[1] for k in before if k[0] == "org_voice_settings"]
        keys.use_new()

        assert _rotate(env_file) == 1
        out, err = capsys.readouterr()
        assert "Nothing was changed" in err
        assert "org_voice_settings" in err
        assert voice_id in err
        assert "auth_token_encrypted" in err
        assert "fake-lost-token" not in out + err
        _no_secret_in(out + err)

        # Every earlier row, rewritable with the old key, is as it was.
        assert _run(db_url, _snapshot) == before

    def test_a_chat_channel_value_neither_key_opens_names_its_field(
        self, keys, db_url, env_file, capsys
    ):
        from cryptography.fernet import Fernet

        from backend.auth.secrets import key_for_seed
        from backend.db.models import BotConnector

        _run(db_url, _write_every_secret)
        lost = "enc:" + Fernet(key_for_seed(OTHER_SEED)).encrypt(b"x").decode()

        async def plant(factory):
            from sqlalchemy import select

            async with factory() as db:
                row = (
                    await db.execute(
                        select(BotConnector).where(BotConnector.name == "Slack")
                    )
                ).scalar_one()
                row.credentials = {**row.credentials, "signing_secret": lost}
                await db.commit()

        _run(db_url, plant)
        before = _run(db_url, _snapshot)
        keys.use_new()
        assert _rotate(env_file) == 1
        _, err = capsys.readouterr()
        assert "bot_connectors" in err and "signing_secret" in err
        assert _run(db_url, _snapshot) == before


async def _plant_as_entered(factory):
    """The MCP server as one saved before its values were encrypted
    (M1-205): token and environment in the columns that held them as
    entered, nothing in the encrypted ones."""
    async with factory() as db:
        await db.execute(
            text(
                "UPDATE mcp_servers SET token = :token, env_vars = :env, "
                "token_encrypted = NULL, env_vars_encrypted = NULL"
            ),
            {
                "token": PLAINTEXTS["mcp_token"],
                "env": json.dumps({"API_KEY": PLAINTEXTS["mcp_env"]}),
            },
        )
        await db.commit()


async def _mcp_columns(factory) -> dict:
    async with factory() as db:
        row = (
            await db.execute(
                text(
                    "SELECT token, env_vars, token_encrypted, env_vars_encrypted "
                    "FROM mcp_servers"
                )
            )
        ).one()
    return dict(row._mapping)


class TestValuesStoredAsEntered:
    """M1-205: an MCP server's token and environment values saved before
    they were encrypted are encrypted by a rotation with the current key and
    counted as rewritten, not taken for values no key opens."""

    def test_a_rotation_encrypts_them_with_the_current_key(
        self, keys, db_url, env_file, capsys
    ):
        from cryptography.fernet import Fernet

        from backend.auth.secrets import key_for_seed

        ids = _run(db_url, _write_every_secret)
        _run(db_url, _plant_as_entered)
        keys.use_new()
        assert _rotate(env_file) == 0
        out, err = capsys.readouterr()
        assert "  mcp_servers: 2 rewritten, 0 already current, 0 skipped" in out
        assert "Rewrote 12 values in one transaction" in out
        _no_secret_in(out + err)

        stored = _run(db_url, _mcp_columns)
        assert stored["token"] is None and stored["env_vars"] is None
        new = Fernet(key_for_seed(NEW_SEED))
        token = new.decrypt(stored["token_encrypted"].encode()).decode()
        env = json.loads(new.decrypt(stored["env_vars_encrypted"].encode()))
        assert (token, env) == (
            PLAINTEXTS["mcp_token"],
            {"API_KEY": PLAINTEXTS["mcp_env"]},
        )
        read = _run(db_url, lambda f: _read_every_secret(f, ids))
        assert (read["mcp_token"], read["mcp_env"]) == (
            PLAINTEXTS["mcp_token"],
            PLAINTEXTS["mcp_env"],
        )

    def test_a_dry_run_counts_them_and_writes_nothing(
        self, keys, db_url, env_file, capsys
    ):
        _run(db_url, _write_every_secret)
        _run(db_url, _plant_as_entered)
        before = _run(db_url, _mcp_columns)
        keys.use_new()
        assert _rotate(env_file, "--dry-run") == 0
        out, _ = capsys.readouterr()
        assert "  mcp_servers: 2 rewritten, 0 already current, 0 skipped" in out
        assert _run(db_url, _mcp_columns) == before


class TestRefusals:
    """Refused before anything is read: the database URL points nowhere, so
    reaching it would fail with another message."""

    @pytest.fixture
    def nowhere(self, tmp_path, monkeypatch):
        url = f"sqlite+aiosqlite:///{tmp_path / 'missing' / 'dir' / 'x.db'}"
        monkeypatch.setenv("OPSMENDER_DATABASE_URL", url)
        path = tmp_path / ".env"
        path.write_text(f"OPSMENDER_DATABASE_URL={url}\n")
        return str(path)

    def test_an_unset_variable_is_refused(self, keys, nowhere, capsys):
        keys.use(NEW_SEED)
        assert _rotate(nowhere) == 1
        _, err = capsys.readouterr()
        assert "--old-key-env names a variable that is not set or is empty" in err
        # The name is not echoed: an operator who typed the key's value in
        # its place would see it printed.
        assert OLD_VAR not in err

    def test_an_empty_variable_is_refused(self, keys, nowhere, capsys, monkeypatch):
        keys.use(NEW_SEED)
        monkeypatch.setenv(OLD_VAR, "")
        assert _rotate(nowhere) == 1
        _, err = capsys.readouterr()
        assert "--old-key-env names a variable that is not set or is empty" in err

    def test_the_current_key_is_refused_as_the_old_one(
        self, keys, nowhere, capsys, monkeypatch
    ):
        keys.use(NEW_SEED)
        monkeypatch.setenv(OLD_VAR, NEW_SEED)
        assert _rotate(nowhere) == 1
        out, err = capsys.readouterr()
        assert f"{OLD_VAR} holds the current key" in err
        _no_secret_in(out + err)

    def test_the_old_key_is_not_an_argument(self, capsys):
        """``--old-key VALUE`` is not taken as an abbreviation of
        ``--old-key-env``, which would treat the value as a name."""
        with pytest.raises(SystemExit) as exc:
            main(["rotate-secrets", "--old-key", OLD_SEED])
        assert exc.value.code == 2
        _, err = capsys.readouterr()
        assert "--old-key-env" in err
        assert OLD_SEED not in err

    @pytest.mark.parametrize(
        "extra",
        [["--old-key", OLD_SEED], [OLD_SEED], [f"--dry-run={OLD_SEED}"]],
        ids=["unknown option", "stray argument", "value on a flag"],
    )
    def test_arguments_it_cannot_read_are_not_echoed(self, extra, capsys):
        with pytest.raises(SystemExit) as exc:
            main(["rotate-secrets", "--old-key-env", OLD_VAR, *extra])
        assert exc.value.code == 2
        _, err = capsys.readouterr()
        assert "--old-key-env takes the name of a variable" in err
        assert OLD_SEED not in err

    def test_other_commands_still_name_what_they_cannot_read(self, capsys):
        with pytest.raises(SystemExit) as exc:
            main(["doctor", "--no-such-flag"])
        assert exc.value.code == 2
        _, err = capsys.readouterr()
        assert "unrecognized arguments: --no-such-flag" in err

    def test_an_old_key_that_is_not_utf8_is_refused(
        self, keys, nowhere, capsys, monkeypatch
    ):
        keys.use(NEW_SEED)
        # An environment value that is not UTF-8 arrives with a surrogate.
        monkeypatch.setenv(OLD_VAR, "fake-bytes-\udcff-key")
        assert _rotate(nowhere) == 1
        _, err = capsys.readouterr()
        assert f"{OLD_VAR} does not hold valid UTF-8 text" in err
        assert "fake-bytes" not in err
        assert "Traceback" not in err


class TestTheKeyFollowsTheEnvFile:
    """``--config FILE``: the key comes from FILE, as the database address
    does and as for a server started with ``serve --config FILE``."""

    @pytest.fixture
    def server_env(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)  # no .env in the working directory
        for name in (
            "OPSMENDER_SECRET_KEY",
            "OPSMENDER_JWT_SECRET",
            "OPSMENDER_DATABASE_URL",
            OLD_VAR,
        ):
            monkeypatch.delenv(name, raising=False)
        url = f"sqlite+aiosqlite:///{tmp_path / 'server.db'}"
        path = tmp_path / "server.env"

        def write(
            jwt_secret: str | None,
            environment: str = "development",
            secret_key: str | None = None,
        ):
            lines = [
                f"OPSMENDER_DATABASE_URL={url}",
                f"OPSMENDER_AUDIT_LOG={tmp_path / 'audit.jsonl'}",
                f"OPSMENDER_ENVIRONMENT={environment}",
            ]
            if jwt_secret is not None:
                lines.append(f"OPSMENDER_JWT_SECRET={jwt_secret}")
            if secret_key is not None:
                lines.append(f"OPSMENDER_SECRET_KEY={secret_key}")
            path.write_text("\n".join(lines) + "\n")

        async def create():
            engine = create_async_engine(url)
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            await engine.dispose()

        asyncio.run(create())
        return url, path, write

    @staticmethod
    def _as_server(path, monkeypatch):
        from backend.config_loader import set_env_path

        monkeypatch.setattr("backend.config_loader._ENV_PATH_OVERRIDE", None)
        set_env_path(path)

    async def _connector(self, factory):
        from backend.db.models import Organization
        from backend.db.repos import IntegrationConnectorRepo

        async with factory() as db:
            org = Organization(name="Server", slug="server")
            db.add(org)
            await db.flush()
            await IntegrationConnectorRepo.create(
                db,
                org.id,
                kind="jenkins",
                name="Jenkins",
                base_url="https://jenkins.example.test",
                auth_type="pat",
                auth={"api_token": PLAINTEXTS["connector"]},
                config={},
                is_enabled=True,
            )
            await db.commit()

    async def _read(self, factory):
        from sqlalchemy import select

        from backend.db.models import IntegrationConnector
        from backend.db.repos import IntegrationConnectorRepo

        async with factory() as db:
            row = (await db.execute(select(IntegrationConnector))).scalar_one()
            return IntegrationConnectorRepo.decrypt_auth(row)

    def test_a_rotation_uses_the_files_key(self, server_env, monkeypatch, capsys):
        url, path, write = server_env
        write(OLD_SEED)
        self._as_server(path, monkeypatch)
        _run(url, self._connector)
        monkeypatch.setattr("backend.config_loader._ENV_PATH_OVERRIDE", None)

        write(NEW_SEED)  # the operator changes the JWT secret in the file
        monkeypatch.setenv(OLD_VAR, OLD_SEED)
        assert _rotate(str(path)) == 0
        out, _ = capsys.readouterr()
        assert f"the current key from OPSMENDER_JWT_SECRET in {path}" in out

        self._as_server(path, monkeypatch)
        assert _run(url, self._read) == {"api_token": PLAINTEXTS["connector"]}

    def test_the_doctor_judges_by_the_files_key(self, server_env, monkeypatch, capsys):
        url, path, write = server_env
        write(NEW_SEED)
        self._as_server(path, monkeypatch)
        _run(url, self._connector)
        monkeypatch.setattr("backend.config_loader._ENV_PATH_OVERRIDE", None)

        with pytest.raises(SystemExit):
            main(["--config", str(path), "doctor"])
        out, _ = capsys.readouterr()
        assert "Stored credentials: 1 stored secret checked; all can be read." in out

    def test_the_built_in_secret_is_named_as_such(
        self, server_env, monkeypatch, capsys
    ):
        url, path, write = server_env
        write(None)
        monkeypatch.setenv(OLD_VAR, OLD_SEED)
        assert _rotate(str(path), "--dry-run") == 0
        out, _ = capsys.readouterr()
        assert (
            "the current key from the built-in development JWT secret (no "
            "OPSMENDER_SECRET_KEY or OPSMENDER_JWT_SECRET is set)"
        ) in out

    @pytest.mark.parametrize("jwt_secret", [None, "change-me-in-production"])
    def test_a_placeholder_key_is_refused_in_production(
        self, server_env, monkeypatch, capsys, jwt_secret
    ):
        url, path, write = server_env
        write(jwt_secret, environment="production")
        monkeypatch.setenv("OPSMENDER_ENVIRONMENT", "production")
        monkeypatch.setenv(OLD_VAR, OLD_SEED)
        assert _rotate(str(path)) == 1
        out, err = capsys.readouterr()
        assert "a placeholder that a production server refuses to start with" in err
        assert out == ""

    def test_a_placeholder_with_spaces_around_it_is_refused_too(
        self, server_env, monkeypatch, capsys
    ):
        """As the server's startup guard reads it: stripped."""
        url, path, write = server_env
        write(None, environment="production")
        monkeypatch.setenv("OPSMENDER_ENVIRONMENT", "production")
        monkeypatch.setenv("OPSMENDER_JWT_SECRET", "change-me-in-production ")
        monkeypatch.setenv(OLD_VAR, OLD_SEED)
        assert _rotate(str(path)) == 1
        _, err = capsys.readouterr()
        assert "a placeholder that a production server refuses to start with" in err

    @pytest.mark.parametrize(
        "jwt_secret", [None, NEW_SEED], ids=["key only", "key and JWT secret"]
    )
    def test_a_secret_key_only_in_the_env_file_is_in_force(
        self, server_env, monkeypatch, capsys, jwt_secret
    ):
        """M1-203: the file's OPSMENDER_SECRET_KEY is read, as by a server
        started from this file, so the rotation is no longer refused."""
        url, path, write = server_env
        write(jwt_secret, secret_key="fake-file-secret-key")
        monkeypatch.setenv(OLD_VAR, OLD_SEED)
        assert _rotate(str(path), "--dry-run") == 0
        out, err = capsys.readouterr()
        assert (
            f"the current key from OPSMENDER_SECRET_KEY in {path}, the old key "
            f"from {OLD_VAR}."
        ) in out
        _no_secret_in(out + err)
        assert "fake-file-secret-key" not in out + err

    def test_the_env_file_as_the_environment_is_not_refused(
        self, server_env, monkeypatch, capsys
    ):
        """Docker Compose loads the env file into the environment."""
        url, path, write = server_env
        write(None, secret_key=NEW_SEED)
        monkeypatch.setenv("OPSMENDER_SECRET_KEY", NEW_SEED)
        monkeypatch.setenv(OLD_VAR, OLD_SEED)
        assert _rotate(str(path), "--dry-run") == 0
        out, _ = capsys.readouterr()
        assert "the current key from OPSMENDER_SECRET_KEY" in out

    @pytest.mark.parametrize(
        ("command", "refused"),
        [("rotate-secrets", False), ("rotate-secrets", True), ("doctor", False)],
        ids=["rotation", "refused rotation", "doctor"],
    )
    def test_the_env_file_override_is_restored(
        self, server_env, monkeypatch, tmp_path, command, refused
    ):
        """After the command, ``AppConfig.load()`` reads what it read before."""
        from backend import config_loader

        url, path, write = server_env
        write(NEW_SEED)
        earlier = tmp_path / "earlier.env"
        earlier.write_text("OPSMENDER_TIER=2\n")
        config_loader.set_env_path(earlier)
        if not refused:
            monkeypatch.setenv(OLD_VAR, OLD_SEED)
        argv = ["--config", str(path), command]
        if command == "rotate-secrets":
            argv += ["--old-key-env", OLD_VAR, "--dry-run"]
        with pytest.raises(SystemExit) as exc:
            main(argv)
        if command == "rotate-secrets":
            assert exc.value.code == (1 if refused else 0)
        assert config_loader._ENV_PATH_OVERRIDE == earlier


class TestDoctorCoversEveryStoredSecret:
    """The doctor's Stored credentials check reads the same inventory as the
    command, so every table the rotation rewrites is checked too."""

    def test_every_unreadable_row_is_named(self, keys, db_url, capsys):
        """Each row by what an operator finds on a page: the connector's,
        channel's and MCP server's names, the user's email; the workspace's
        settings by their kind alone (one workspace per instance)."""
        from backend import doctor

        _run(db_url, _write_every_secret)
        keys.use_new()
        (result,) = _run(db_url, doctor.check_stored_credentials)
        assert result.status == "warn"
        assert result.detail.startswith(
            "8 rows cannot be read with this server's secret key: connector "
            "Jenkins, chat channel Slack, SSO settings, MFA enrolment of "
            "rotation@example.test, MCP server remote, OAuth tokens of MCP "
            "server remote, email settings, voice settings."
        )
        assert "opsmender rotate-secrets" in result.detail
        _no_secret_in(result.detail)

    def test_a_connector_whose_credentials_are_not_json_is_named(self, keys, db_url):
        """As the connector page calls it unreadable (``decrypt_auth`` raises
        on text that is not JSON); JSON that is not an object it shows as no
        credentials, so it is not named."""
        from backend import doctor
        from backend.auth.secrets import encrypt_secret
        from backend.db.models import IntegrationConnector, Organization

        async def write(factory):
            async with factory() as db:
                org = Organization(name="Doctor", slug="doctor")
                db.add(org)
                await db.flush()
                for name, stored in (
                    ("Not JSON", "fake-not-json"),
                    ("A list", "[]"),
                    ("Good", '{"api_token": "fake-token"}'),
                ):
                    db.add(
                        IntegrationConnector(
                            org_id=org.id,
                            kind="jenkins",
                            name=name,
                            auth_encrypted=encrypt_secret(stored),
                            config={},
                        )
                    )
                await db.commit()

        _run(db_url, write)
        (result,) = _run(db_url, doctor.check_stored_credentials)
        assert result.status == "warn"
        assert result.detail.startswith(
            "1 row cannot be read with this server's secret key: connector Not JSON."
        )
        _no_secret_in(result.detail)
        assert "fake-not-json" not in result.detail

    def test_an_mfa_secret_alone_is_named(self, keys, db_url):
        from backend import doctor
        from backend.api.routes import mfa
        from backend.db.models import Organization, User

        user_id = uuid.uuid4()

        async def enrol(factory):
            async with factory() as db:
                org = Organization(name="Doctor", slug="doctor")
                user = User(
                    id=user_id,
                    email="mfa@example.test",
                    password_hash="not-a-real-hash",
                )
                db.add_all([org, user])
                await db.flush()
                await mfa.setup_mfa(user=user, _org_id=org.id, db=db)

        _run(db_url, enrol)
        keys.use_new()
        (result,) = _run(db_url, doctor.check_stored_credentials)
        assert result.status == "warn"
        assert result.detail.startswith(
            "1 row cannot be read with this server's secret key: MFA "
            "enrolment of mfa@example.test."
        )

    def test_a_row_whose_named_row_is_gone_is_still_named(self, keys, db_url):
        """The names come through outer joins: an MFA row without its user
        and OAuth tokens without their MCP server are still named, by row
        id, and counted. Both foreign keys cascade, so PostgreSQL cannot
        hold such rows; the test database does not enforce foreign keys,
        which lets the test write them."""
        from backend import doctor
        from backend.auth.secrets import encrypt_secret
        from backend.db.models import MCPServerOAuthToken, Organization, UserMFA

        user_id, token_id = uuid.uuid4(), uuid.uuid4()

        async def orphans(factory):
            async with factory() as db:
                org = Organization(name="Doctor", slug="doctor")
                db.add(org)
                await db.flush()
                db.add(
                    UserMFA(
                        user_id=user_id,
                        totp_secret_encrypted=encrypt_secret("fake-totp"),
                        recovery_codes=[],
                    )
                )
                db.add(
                    MCPServerOAuthToken(
                        id=token_id,
                        org_id=org.id,
                        mcp_server_id=uuid.uuid4(),
                        access_token_encrypted=encrypt_secret("fake-access"),
                    )
                )
                await db.commit()

        _run(db_url, orphans)
        keys.use_new()
        (result,) = _run(db_url, doctor.check_stored_credentials)
        assert result.status == "warn"
        assert result.detail.startswith(
            "2 rows cannot be read with this server's secret key: MFA "
            f"enrolment of {user_id}, OAuth tokens of MCP server {token_id}."
        )


# ---------------------------------------------------------------------------
# Guards: a new encrypted column or encrypting call site must be taught to
# the rotation (and so to the doctor), not missed silently.
# ---------------------------------------------------------------------------

REPO = pathlib.Path(__file__).resolve().parents[1]

# Each module that encrypts a value for storage, the number of calls it
# makes, and where the values go. A new call here means a new stored value:
# add its column to ENCRYPTED_COLUMNS in backend/auth/stored_secrets.py and a
# writer and reader to the test above, then update this count.
ENCRYPTING_CALLS = {
    # bot_connectors.credentials
    "backend/api/routes/bot_connectors.py": 1,
    "backend/api/routes/bot_oauth.py": 1,
    "backend/bots/connectors/credentials.py": 3,
    # org_email_settings.password_encrypted, org_sso_configs.client_secret_encrypted
    "backend/api/routes/organizations.py": 2,
    # user_mfa.totp_secret_encrypted
    "backend/api/routes/mfa.py": 1,
    # mcp_servers.token_encrypted and env_vars_encrypted
    "backend/db/models.py": 2,
    # org_voice_settings.auth_token_encrypted
    "backend/api/routes/voice_settings.py": 1,
    # mcp_server_oauth_tokens (three columns), integration_connectors.auth_encrypted
    "backend/db/repos.py": 9,
}
ENCRYPTING_NAMES = {"encrypt_secret", "seal", "seal_credentials"}
# Only these modules build a cipher themselves.
FERNET_MODULES = {"backend/auth/secrets.py", "backend/auth/stored_secrets.py"}


def _python_sources():
    for top in ("backend", "cli", "scripts"):
        for path in sorted((REPO / top).rglob("*.py")):
            if "migrations" in path.parts:
                continue
            yield path.relative_to(REPO).as_posix(), ast.parse(path.read_text())


def _encrypting_calls(sources) -> tuple[dict[str, int], set[str]]:
    """The encrypting calls per module, and the modules building a cipher."""
    found: dict[str, int] = {}
    ciphers: set[str] = set()
    for module, tree in sources:
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                name = getattr(func, "id", None) or getattr(func, "attr", None)
                if name in ENCRYPTING_NAMES:
                    found[module] = found.get(module, 0) + 1
            if isinstance(node, ast.Name | ast.Attribute):
                name = getattr(node, "id", None) or getattr(node, "attr", None)
                if name in {"Fernet", "MultiFernet"}:
                    ciphers.add(module)
            if isinstance(node, ast.ImportFrom) and node.module == (
                "cryptography.fernet"
            ):
                ciphers.add(module)
    return found, ciphers


def _named_but_not_listed(entries) -> set[tuple[str, str]]:
    """The columns named ``*_encrypted`` that *entries* do not list. A listed
    column of another name, or another sealed JSON column, is held to the
    rotation by COLUMNS and by tests/encrypted_writes.py (M1-206)."""
    named = {
        (table.name, column.name)
        for table in Base.metadata.sorted_tables
        for column in table.columns
        if column.name.endswith("_encrypted")
    }
    return named - {(entry.table, entry.column) for entry in entries}


class TestInventoryGuards:
    def test_the_inventory_is_every_encrypted_column(self):
        from backend.auth.stored_secrets import ENCRYPTED_COLUMNS

        listed = [(entry.table, entry.column) for entry in ENCRYPTED_COLUMNS]
        assert listed == [(table, column) for table, _, column in COLUMNS]
        assert _named_but_not_listed(ENCRYPTED_COLUMNS) == set()

    def test_a_listed_column_of_another_name_is_accepted(self):
        """M1-206: a column not named ``*_encrypted``, or a second sealed
        JSON column, may be listed; a named column must still be."""
        from backend.auth.stored_secrets import ENCRYPTED_COLUMNS, EncryptedColumn
        from backend.db.models import IntegrationConnector

        others = [
            EncryptedColumn(IntegrationConnector, "base_url", "x"),
            EncryptedColumn(IntegrationConnector, "config", "x", sealed=True),
        ]
        assert _named_but_not_listed([*ENCRYPTED_COLUMNS, *others]) == set()
        assert _named_but_not_listed(ENCRYPTED_COLUMNS[1:]) == {
            ("integration_connectors", "auth_encrypted")
        }
        # Also on a table whose other encrypted columns are listed.
        without_refresh = [
            entry
            for entry in ENCRYPTED_COLUMNS
            if entry.column != "refresh_token_encrypted"
        ]
        assert _named_but_not_listed(without_refresh) == {
            ("mcp_server_oauth_tokens", "refresh_token_encrypted")
        }

    def test_every_encrypting_call_site_is_known(self):
        found, ciphers = _encrypting_calls(_python_sources())
        assert found == ENCRYPTING_CALLS
        assert ciphers == FERNET_MODULES

    def test_a_new_call_site_is_caught_until_it_is_counted(self):
        """M1-206: an encrypting call added to a module, here a new one."""
        scratch = ("backend/scratch.py", ast.parse("seal(value)\nencrypt_secret(x)"))
        found, _ = _encrypting_calls([*_python_sources(), scratch])
        assert found != ENCRYPTING_CALLS
        # Counted, the guard's comparison holds again.
        counted = {**ENCRYPTING_CALLS, "backend/scratch.py": 2}
        assert found == counted
        found, _ = _encrypting_calls([*_python_sources(), scratch, scratch])
        assert found != counted
