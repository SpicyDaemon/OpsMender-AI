"""Tests for the ``opsmender config`` CLI command."""

from __future__ import annotations

import asyncio
import json
import re

import pytest
import uuid

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cli.opsmender import main, _parse_args
from backend.db.models import Base
from backend.db.repos import ModelConfigRepo


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

TEST_ORG_ID = uuid.UUID("00000000-0000-0000-0000-000000000000")


MINIMAL_CFG = "OPSMENDER_TIER=2\nOPSMENDER_LOG_LEVEL=INFO\nOPSMENDER_AUDIT_LOG=./logs/audit.jsonl\n"

CFG_WITH_SERVER = (
    "OPSMENDER_MCP_SERVERS_JSON="
    + json.dumps(
        [
            {
                "name": "k8s",
                "transport": "stdio",
                "command": "npx",
                "args": ["-y", "@anthropic/mcp-server-k8s"],
            }
        ]
    )
    + "\n"
    + "OPSMENDER_TIER=2\n"
    + "OPSMENDER_LOG_LEVEL=DEBUG\n"
    + "OPSMENDER_AUDIT_LOG=./logs/audit.jsonl\n"
)


def _write_cfg(tmp_path, content=MINIMAL_CFG):
    cfg = tmp_path / ".env"
    cfg.write_text(content)
    return str(cfg)


# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------


class TestConfigArgParsing:
    def test_config_subcommand(self):
        args = _parse_args(["config"])
        assert args.command == "config"
        assert args.json_output is False
        assert args.validate is False

    def test_config_json_flag(self):
        args = _parse_args(["config", "--json"])
        assert args.json_output is True

    def test_config_validate_flag(self):
        args = _parse_args(["config", "--validate"])
        assert args.validate is True

    def test_config_validate_with_skill(self):
        args = _parse_args(["config", "--validate", "--skill-file", "foo.md"])
        assert args.skill_file == "foo.md"

    def test_config_model_list_subcommand(self):
        args = _parse_args(["config", "model", "list", "--provider", "openai"])
        assert args.command == "config"
        assert args.config_command == "model"
        assert args.model_command == "list"
        assert args.provider == "openai"

    def test_config_model_set_subcommand(self):
        args = _parse_args(
            [
                "config",
                "model",
                "set",
                "--provider",
                "ollama",
                "--model-id",
                "llama3.2",
            ]
        )
        assert args.command == "config"
        assert args.config_command == "model"
        assert args.model_command == "set"
        assert args.provider == "ollama"
        assert args.model_id == "llama3.2"

    def test_config_model_set_bedrock_region_flags(self):
        args = _parse_args(
            [
                "config",
                "model",
                "set",
                "--provider",
                "bedrock",
                "--model-id",
                "anthropic.claude-sonnet-4-6",
                "--region",
                "us-east-1",
                "--profile",
                "prod",
            ]
        )
        assert args.provider == "bedrock"
        assert args.region == "us-east-1"
        assert args.profile == "prod"

    def test_config_model_set_vertex_project_location_flags(self):
        args = _parse_args(
            [
                "config",
                "model",
                "set",
                "--provider",
                "vertex_ai",
                "--model-id",
                "google/gemini-2.5-flash",
                "--project",
                "opsmender-prod",
                "--location",
                "us-central1",
            ]
        )
        assert args.provider == "vertex_ai"
        assert args.project == "opsmender-prod"
        assert args.location == "us-central1"

    @pytest.mark.parametrize("provider", ["qwen", "deepseek", "kimi", "lmstudio"])
    def test_config_model_commands_accept_the_named_vendors(self, provider):
        listed = _parse_args(["config", "model", "list", "--provider", provider])
        assert listed.provider == provider

        saved = _parse_args(
            ["config", "model", "set", "--provider", provider, "--model-id", "m"]
        )
        assert saved.provider == provider

        bootstrapped = _parse_args(
            ["config", "model", "bootstrap", "--provider", provider]
        )
        assert bootstrapped.provider == provider


# ---------------------------------------------------------------------------
# Default display
# ---------------------------------------------------------------------------


class TestConfigDisplay:
    def test_shows_summary(self, tmp_path, capsys):
        cfg_path = _write_cfg(tmp_path)
        with pytest.raises(SystemExit) as exc_info:
            main(["--config", cfg_path, "config"])
        assert exc_info.value.code == 0
        out = capsys.readouterr().out
        assert "Tier:" in out
        assert "2" in out
        assert "Audit log:" in out
        assert "(none configured)" in out

    def test_shows_mcp_servers(self, tmp_path, capsys):
        cfg_path = _write_cfg(tmp_path, CFG_WITH_SERVER)
        with pytest.raises(SystemExit) as exc_info:
            main(["--config", cfg_path, "config"])
        assert exc_info.value.code == 0
        out = capsys.readouterr().out
        assert "k8s" in out
        assert "stdio" in out


# ---------------------------------------------------------------------------
# JSON output
# ---------------------------------------------------------------------------


class TestConfigJSON:
    def test_json_output(self, tmp_path, capsys):
        cfg_path = _write_cfg(tmp_path)
        with pytest.raises(SystemExit) as exc_info:
            main(["--config", cfg_path, "config", "--json"])
        assert exc_info.value.code == 0
        data = json.loads(capsys.readouterr().out)
        assert data["tiers"]["default"] == 2
        assert data["audit"]["output"] == "./logs/audit.jsonl"
        assert data["mcp_servers"] == []

    def test_json_output_with_servers(self, tmp_path, capsys):
        cfg_path = _write_cfg(tmp_path, CFG_WITH_SERVER)
        with pytest.raises(SystemExit) as exc_info:
            main(["--config", cfg_path, "config", "--json"])
        assert exc_info.value.code == 0
        data = json.loads(capsys.readouterr().out)
        assert len(data["mcp_servers"]) == 1
        assert data["mcp_servers"][0]["name"] == "k8s"


# A distinct fake value in every setting that holds a secret or can carry
# one, set through the environment as a deployment sets them.
PLANTED_SECRETS = {
    "OPSMENDER_JWT_SECRET": "fake-jwt-secret-p01",
    "OPSMENDER_BOOTSTRAP_ADMIN_PASSWORD": "fake-admin-password-p02",
    "OPSMENDER_SMTP_PASSWORD": "fake-smtp-password-p03",
    "OPSMENDER_SLACK_OAUTH_CLIENT_SECRET": "fake-slack-secret-p04",
    "OPSMENDER_DISCORD_OAUTH_CLIENT_SECRET": "fake-discord-secret-p05",
    "OPSMENDER_SAML_SP_KEY": "fake-saml-private-key-p06",
    "AUDIT_ARCHIVE_AWS_ACCESS_KEY_ID": "fake-aws-key-id-p07",
    "AUDIT_ARCHIVE_AWS_ACCESS_KEY_SECRET": "fake-aws-key-secret-p08",
    "OPSMENDER_DATABASE_URL": (
        "postgresql+asyncpg://fake-db-user-p09:fake-db-password-p10"
        "@db.example.test:5432/opsmender"
    ),
    "OPSMENDER_LOCAL_POSTGRES_URL": (
        "postgresql+asyncpg://opsmender:fake-local-password-p11"
        "@localhost:5432/opsmender"
    ),
    "AUDIT_ARCHIVE_S3_ENDPOINT_URL": (
        "https://fake-s3-user-p12:fake-s3-password-p13@s3.example.test"
    ),
    "OPSMENDER_PUBLIC_BASE_URL": "https://fake-base-token-p14@ops.example.test",
    "OLLAMA_BASE_URL": "http://fake-ollama-user-p15:fake-ollama-p16@ollama.test:11434",
    "LMSTUDIO_BASE_URL": "http://lmstudio.test:1234/v1?api_key=fake-lmstudio-p17",
    "AZURE_OPENAI_ENDPOINT": "https://azure.example.test/?api-key=fake-azure-p18",
    "OPSMENDER_OPENAI_COMPATIBLE_BASE_URL": (
        "https://fake-compat-user-p19:fake-compat-p20@llm.example.test/v1"
    ),
    "OPSMENDER_MCP_SERVERS_JSON": json.dumps(
        [
            {
                "name": "remote-tools",
                "transport": "http",
                "url": "https://fake-mcp-user-p21:fake-mcp-p22@mcp.example.test/mcp",
                "token": "fake-mcp-token-p23",
            },
            {
                "name": "local-tools",
                "transport": "stdio",
                "command": "npx",
                "args": [
                    "--db",
                    "postgresql://u:fake-arg-password-p24@db.test/x",
                    "--access-token",
                    "fake-arg-token-p26",
                    "--api-key=fake-arg-key-p27",
                    "--port",
                    "8080",
                ],
                "env": {"TOOL_CREDENTIAL": "fake-mcp-env-p25"},
            },
        ]
    ),
}
# Each planted fake value: the "pNN" markers above, read back from the text.
PLANTED_VALUES = [
    part
    for value in PLANTED_SECRETS.values()
    for part in re.findall(r"fake-[a-z0-9-]*?-p\d\d", value)
]

NON_SECRET_SETTINGS = (
    "OPSMENDER_TIER=1\n"
    "OPSMENDER_LOG_LEVEL=DEBUG\n"
    "OPSMENDER_SMTP_HOST=smtp.example.test\n"
    "OPSMENDER_SMTP_USER=mailer\n"
    "OPSMENDER_SLACK_OAUTH_CLIENT_ID=visible-slack-client-id\n"
    "OPSMENDER_BOOTSTRAP_ADMIN_EMAIL=admin@example.test\n"
)


class TestConfigPrintsNoSecrets:
    """M1-188: neither form of `opsmender config` prints a secret setting."""

    @pytest.fixture()
    def planted(self, tmp_path, monkeypatch):
        for key, value in PLANTED_SECRETS.items():
            monkeypatch.setenv(key, value)
        assert len(PLANTED_VALUES) == 27
        return _write_cfg(tmp_path, NON_SECRET_SETTINGS)

    def test_json_prints_no_planted_secret(self, planted, capsys):
        with pytest.raises(SystemExit) as exc_info:
            main(["--config", planted, "config", "--json"])
        assert exc_info.value.code == 0
        captured = capsys.readouterr()
        printed = captured.out + captured.err
        leaked = [value for value in PLANTED_VALUES if value in printed]
        assert leaked == []

        data = json.loads(captured.out)
        # The other settings keep their real values.
        assert data["app"]["tier"] == 1
        assert data["app"]["log_level"] == "DEBUG"
        assert data["smtp"]["host"] == "smtp.example.test"
        assert data["smtp"]["user"] == "mailer"
        assert data["bot_oauth"]["slack_client_id"] == "visible-slack-client-id"
        assert data["people"]["bootstrap_admin_email"] == "admin@example.test"
        assert data["mcp_servers"][1]["command"] == "npx"
        assert data["mcp_servers"][1]["env"] == {"TOOL_CREDENTIAL": "[masked]"}
        # A secret flag's value is masked, in either form; other args show.
        assert data["mcp_servers"][1]["args"] == [
            "--db",
            "postgresql://[masked]@db.test/x",
            "--access-token",
            "[masked]",
            "--api-key=[masked]",
            "--port",
            "8080",
        ]
        # A set secret reads as set; an unset one stays unset.
        assert data["auth"]["jwt_secret"] == "[masked]"
        assert data["smtp"]["password"] == "[masked]"
        assert data["saml"]["sp_cert"] is None
        # A URL keeps its scheme, host, port and path.
        assert data["db"]["url"] == (
            "postgresql+asyncpg://[masked]@db.example.test:5432/opsmender"
        )
        assert data["db"]["sqlite_url"] == "sqlite+aiosqlite:///./opsmender-local.db"
        assert data["providers"]["lmstudio_base_url"] == (
            "http://lmstudio.test:1234/v1?[masked]"
        )
        assert data["mcp_servers"][0]["url"] == (
            "https://[masked]@mcp.example.test/mcp"
        )

    def test_text_form_prints_no_planted_secret(self, planted, capsys):
        with pytest.raises(SystemExit) as exc_info:
            main(["--config", planted, "config"])
        assert exc_info.value.code == 0
        captured = capsys.readouterr()
        printed = captured.out + captured.err
        assert [value for value in PLANTED_VALUES if value in printed] == []
        assert "remote-tools (http) -> https://[masked]@mcp.example.test/mcp" in (
            captured.out
        )
        assert "Tier:        1" in captured.out


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


class TestConfigValidate:
    def test_valid_config_passes(self, tmp_path, capsys):
        cfg_path = _write_cfg(tmp_path)
        with pytest.raises(SystemExit) as exc_info:
            main(["--config", cfg_path, "config", "--validate"])
        assert exc_info.value.code == 0
        out = capsys.readouterr().out
        assert "Validation OK" in out

    def test_invalid_tier_fails(self, tmp_path, capsys):
        bad_cfg = "OPSMENDER_TIER=9\nOPSMENDER_LOG_LEVEL=INFO\nOPSMENDER_AUDIT_LOG=./logs/audit.jsonl\n"
        cfg_path = _write_cfg(tmp_path, bad_cfg)
        with pytest.raises(SystemExit) as exc_info:
            main(["--config", cfg_path, "config", "--validate"])
        assert exc_info.value.code == 1
        out = capsys.readouterr().out
        assert "tiers.default must be 0-3" in out

    def test_missing_tier_uses_default(self, tmp_path, capsys):
        cfg_path = _write_cfg(tmp_path, "OPSMENDER_LOG_LEVEL=INFO\n")
        with pytest.raises(SystemExit) as exc_info:
            main(["--config", cfg_path, "config", "--validate"])
        assert exc_info.value.code == 0
        out = capsys.readouterr().out
        assert "Validation OK" in out

    def test_validate_with_valid_skill_file(self, tmp_path, capsys):
        cfg_path = _write_cfg(tmp_path)
        with pytest.raises(SystemExit) as exc_info:
            main(
                [
                    "--config",
                    cfg_path,
                    "config",
                    "--validate",
                    "--skill-file",
                    "examples/SKILL.md",
                ]
            )
        assert exc_info.value.code == 0
        out = capsys.readouterr().out
        assert "Validation OK" in out
        assert "operations" in out

    def test_validate_with_missing_skill_file(self, tmp_path, capsys):
        cfg_path = _write_cfg(tmp_path)
        with pytest.raises(SystemExit) as exc_info:
            main(
                [
                    "--config",
                    cfg_path,
                    "config",
                    "--validate",
                    "--skill-file",
                    "/tmp/nonexistent.md",
                ]
            )
        assert exc_info.value.code == 1
        out = capsys.readouterr().out
        assert "Skill file not found" in out


def _create_sqlite_schema(database_url: str) -> None:
    async def _run() -> None:
        engine = create_async_engine(database_url, echo=False)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await engine.dispose()

    asyncio.run(_run())


class TestConfigModel:
    def test_model_list_json_output(self, tmp_path, capsys, monkeypatch):
        cfg_path = _write_cfg(tmp_path)

        def _discover_models(self, **kwargs):
            assert kwargs["provider"] == "openai"
            return [
                {
                    "provider": "openai",
                    "label": "OpenAI",
                    "default_model_id": "gpt-4o",
                    "default_api_key_env_var": "OPENAI_API_KEY",
                    "requires_api_key": True,
                    "requires_base_url": False,
                    "requires_api_version": False,
                    "available": True,
                    "models": ["gpt-4o", "gpt-4o-mini"],
                    "error": None,
                }
            ]

        monkeypatch.setattr(
            "cli.opsmender.ProviderRegistry.discover_models", _discover_models
        )

        with pytest.raises(SystemExit) as exc_info:
            main(
                [
                    "--config",
                    cfg_path,
                    "config",
                    "model",
                    "list",
                    "--provider",
                    "openai",
                    "--json",
                ]
            )
        assert exc_info.value.code == 0
        data = json.loads(capsys.readouterr().out)
        assert data["total"] == 1
        assert data["items"][0]["provider"] == "openai"
        assert data["items"][0]["models"] == ["gpt-4o", "gpt-4o-mini"]

    def test_model_set_persists_default_config(self, tmp_path, capsys, monkeypatch):
        cfg_path = _write_cfg(tmp_path)
        db_path = tmp_path / "opsmender.db"
        database_url = f"sqlite+aiosqlite:///{db_path}"
        _create_sqlite_schema(database_url)
        monkeypatch.setenv("OPSMENDER_DATABASE_URL", database_url)
        monkeypatch.setattr(
            "cli.opsmender.ProviderRegistry.validate_model_config",
            lambda self, **kwargs: type(
                "_Validation",
                (),
                {"warnings": []},
            )(),
        )

        with pytest.raises(SystemExit) as exc_info:
            main(
                [
                    "--config",
                    cfg_path,
                    "config",
                    "model",
                    "set",
                    "--provider",
                    "ollama",
                    "--model-id",
                    "llama3.2",
                    "--base-url",
                    "http://localhost:11434",
                    "--json",
                ]
            )
        assert exc_info.value.code == 0
        data = json.loads(capsys.readouterr().out)
        assert data["config"]["provider"] == "ollama"
        assert data["config"]["model_id"] == "llama3.2"
        assert data["config"]["is_default"] is True
        assert data["warnings"] == []

        async def _verify() -> None:
            engine = create_async_engine(database_url, echo=False)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as session:
                default = await ModelConfigRepo.get_default(session, TEST_ORG_ID)
                assert default is not None
                assert default.provider == "ollama"
                assert default.model_id == "llama3.2"
                assert default.base_url == "http://localhost:11434"
            await engine.dispose()

        asyncio.run(_verify())

    def test_model_set_bedrock_persists_provider_meta(
        self, tmp_path, capsys, monkeypatch
    ):
        cfg_path = _write_cfg(tmp_path)
        db_path = tmp_path / "opsmender.db"
        database_url = f"sqlite+aiosqlite:///{db_path}"
        _create_sqlite_schema(database_url)
        monkeypatch.setenv("OPSMENDER_DATABASE_URL", database_url)
        captured_kwargs: dict[str, object] = {}

        def _validate(self, **kwargs):
            captured_kwargs.update(kwargs)
            return type("_Validation", (), {"warnings": []})()

        monkeypatch.setattr(
            "cli.opsmender.ProviderRegistry.validate_model_config",
            _validate,
        )

        with pytest.raises(SystemExit) as exc_info:
            main(
                [
                    "--config",
                    cfg_path,
                    "config",
                    "model",
                    "set",
                    "--provider",
                    "bedrock",
                    "--model-id",
                    "anthropic.claude-sonnet-4-6",
                    "--region",
                    "us-east-1",
                    "--profile",
                    "prod",
                    "--json",
                ]
            )
        assert exc_info.value.code == 0
        data = json.loads(capsys.readouterr().out)
        assert data["config"]["provider_meta"] == {
            "region": "us-east-1",
            "profile": "prod",
        }
        assert captured_kwargs["provider_meta"] == {
            "region": "us-east-1",
            "profile": "prod",
        }

    def test_model_set_vertex_persists_provider_meta(
        self, tmp_path, capsys, monkeypatch
    ):
        cfg_path = _write_cfg(tmp_path)
        db_path = tmp_path / "opsmender.db"
        database_url = f"sqlite+aiosqlite:///{db_path}"
        _create_sqlite_schema(database_url)
        monkeypatch.setenv("OPSMENDER_DATABASE_URL", database_url)
        captured_kwargs: dict[str, object] = {}

        def _validate(self, **kwargs):
            captured_kwargs.update(kwargs)
            return type("_Validation", (), {"warnings": []})()

        monkeypatch.setattr(
            "cli.opsmender.ProviderRegistry.validate_model_config",
            _validate,
        )

        with pytest.raises(SystemExit) as exc_info:
            main(
                [
                    "--config",
                    cfg_path,
                    "config",
                    "model",
                    "set",
                    "--provider",
                    "vertex_ai",
                    "--model-id",
                    "google/gemini-2.5-flash",
                    "--project",
                    "opsmender-prod",
                    "--location",
                    "us-central1",
                    "--json",
                ]
            )
        assert exc_info.value.code == 0
        data = json.loads(capsys.readouterr().out)
        assert data["config"]["provider_meta"] == {
            "project": "opsmender-prod",
            "location": "us-central1",
        }
        assert captured_kwargs["provider_meta"] == {
            "project": "opsmender-prod",
            "location": "us-central1",
        }

    def test_model_set_validation_error_returns_nonzero(
        self, tmp_path, capsys, monkeypatch
    ):
        cfg_path = _write_cfg(tmp_path)
        monkeypatch.setattr(
            "cli.opsmender.ProviderRegistry.validate_model_config",
            lambda self, **kwargs: (_ for _ in ()).throw(ValueError("bad model")),
        )

        with pytest.raises(SystemExit) as exc_info:
            main(
                [
                    "--config",
                    cfg_path,
                    "config",
                    "model",
                    "set",
                    "--provider",
                    "openai",
                    "--model-id",
                    "bad-model",
                ]
            )
        assert exc_info.value.code == 1
        assert "bad model" in capsys.readouterr().err

    def test_model_bootstrap_prompts_and_prints_warnings(
        self, tmp_path, capsys, monkeypatch
    ):
        cfg_path = _write_cfg(tmp_path)
        db_path = tmp_path / "opsmender.db"
        database_url = f"sqlite+aiosqlite:///{db_path}"
        _create_sqlite_schema(database_url)
        monkeypatch.setenv("OPSMENDER_DATABASE_URL", database_url)
        answers = iter(
            [
                "openai",
                "gpt-5-custom",
                "OPENAI_API_KEY",
            ]
        )
        monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
        monkeypatch.setattr(
            "cli.opsmender.ProviderRegistry.validate_model_config",
            lambda self, **kwargs: type(
                "_Validation",
                (),
                {
                    "warnings": [
                        type(
                            "_Warning",
                            (),
                            {
                                "code": "model_not_reported",
                                "message": "Manual model ID saved with warning.",
                            },
                        )()
                    ]
                },
            )(),
        )

        with pytest.raises(SystemExit) as exc_info:
            main(["--config", cfg_path, "config", "model", "bootstrap"])

        assert exc_info.value.code == 0
        captured = capsys.readouterr()
        assert "provider=openai" in captured.out
        assert "Manual model ID saved with warning." in captured.err

    def test_model_bootstrap_with_flags_skips_prompts(
        self, tmp_path, capsys, monkeypatch
    ):
        cfg_path = _write_cfg(tmp_path)
        db_path = tmp_path / "opsmender.db"
        database_url = f"sqlite+aiosqlite:///{db_path}"
        _create_sqlite_schema(database_url)
        monkeypatch.setenv("OPSMENDER_DATABASE_URL", database_url)
        captured_kwargs: dict[str, object] = {}

        def _validate(self, **kwargs):
            captured_kwargs.update(kwargs)
            return type("_Validation", (), {"warnings": []})()

        monkeypatch.setattr(
            "cli.opsmender.ProviderRegistry.validate_model_config",
            _validate,
        )

        def _boom(prompt=""):
            raise AssertionError(
                f"bootstrap should not prompt when all flags are supplied; got prompt={prompt!r}"
            )

        monkeypatch.setattr("builtins.input", _boom)

        with pytest.raises(SystemExit) as exc_info:
            main(
                [
                    "--config",
                    cfg_path,
                    "config",
                    "model",
                    "bootstrap",
                    "--provider",
                    "ollama",
                    "--model-id",
                    "llama3.2",
                    "--base-url",
                    "http://localhost:11434",
                ]
            )

        assert exc_info.value.code == 0
        out = capsys.readouterr().out
        assert "provider=ollama" in out
        assert captured_kwargs["provider"] == "ollama"
        assert captured_kwargs["model_id"] == "llama3.2"
        assert captured_kwargs["base_url"] == "http://localhost:11434"
        assert captured_kwargs["allow_unverified"] is True

        async def _verify() -> None:
            engine = create_async_engine(database_url, echo=False)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as session:
                default = await ModelConfigRepo.get_default(session, TEST_ORG_ID)
                assert default is not None
                assert default.provider == "ollama"
                assert default.model_id == "llama3.2"
                assert default.name == "ollama:llama3.2"
                assert default.is_default is True
            await engine.dispose()

        asyncio.run(_verify())

    def test_model_bootstrap_azure_prompts_base_url_and_api_version(
        self, tmp_path, capsys, monkeypatch
    ):
        cfg_path = _write_cfg(tmp_path)
        db_path = tmp_path / "opsmender.db"
        database_url = f"sqlite+aiosqlite:///{db_path}"
        _create_sqlite_schema(database_url)
        monkeypatch.setenv("OPSMENDER_DATABASE_URL", database_url)
        captured_kwargs: dict[str, object] = {}

        def _validate(self, **kwargs):
            captured_kwargs.update(kwargs)
            return type("_Validation", (), {"warnings": []})()

        monkeypatch.setattr(
            "cli.opsmender.ProviderRegistry.validate_model_config",
            _validate,
        )
        prompts_seen: list[str] = []
        answers = iter(
            [
                "https://example-resource.openai.azure.com/",
                "2024-10-21",
            ]
        )

        def _fake_input(prompt=""):
            prompts_seen.append(prompt)
            return next(answers)

        monkeypatch.setattr("builtins.input", _fake_input)

        with pytest.raises(SystemExit) as exc_info:
            main(
                [
                    "--config",
                    cfg_path,
                    "config",
                    "model",
                    "bootstrap",
                    "--provider",
                    "azure_openai",
                    "--model-id",
                    "deploy-gpt4",
                    "--api-key-env-var",
                    "AZURE_OPENAI_API_KEY",
                ]
            )

        assert exc_info.value.code == 0
        assert captured_kwargs["provider"] == "azure_openai"
        assert (
            captured_kwargs["base_url"] == "https://example-resource.openai.azure.com/"
        )
        assert captured_kwargs["api_version"] == "2024-10-21"
        prompt_blob = " ".join(prompts_seen)
        assert "Base URL" in prompt_blob
        assert "API version" in prompt_blob

    def test_model_bootstrap_bedrock_prompts_region_and_optional_profile(
        self, tmp_path, capsys, monkeypatch
    ):
        cfg_path = _write_cfg(tmp_path)
        db_path = tmp_path / "opsmender.db"
        database_url = f"sqlite+aiosqlite:///{db_path}"
        _create_sqlite_schema(database_url)
        monkeypatch.setenv("OPSMENDER_DATABASE_URL", database_url)
        captured_kwargs: dict[str, object] = {}

        def _validate(self, **kwargs):
            captured_kwargs.update(kwargs)
            return type("_Validation", (), {"warnings": []})()

        monkeypatch.setattr(
            "cli.opsmender.ProviderRegistry.validate_model_config",
            _validate,
        )
        prompts_seen: list[str] = []
        answers = iter(["us-east-1", "prod"])

        def _fake_input(prompt=""):
            prompts_seen.append(prompt)
            return next(answers)

        monkeypatch.setattr("builtins.input", _fake_input)

        with pytest.raises(SystemExit) as exc_info:
            main(
                [
                    "--config",
                    cfg_path,
                    "config",
                    "model",
                    "bootstrap",
                    "--provider",
                    "bedrock",
                    "--model-id",
                    "anthropic.claude-sonnet-4-6",
                ]
            )

        assert exc_info.value.code == 0
        assert captured_kwargs["provider_meta"] == {
            "region": "us-east-1",
            "profile": "prod",
        }
        prompt_blob = " ".join(prompts_seen)
        assert "AWS region" in prompt_blob
        assert "AWS profile name" in prompt_blob

    def test_model_bootstrap_vertex_prompts_project_and_location(
        self, tmp_path, capsys, monkeypatch
    ):
        cfg_path = _write_cfg(tmp_path)
        db_path = tmp_path / "opsmender.db"
        database_url = f"sqlite+aiosqlite:///{db_path}"
        _create_sqlite_schema(database_url)
        monkeypatch.setenv("OPSMENDER_DATABASE_URL", database_url)
        captured_kwargs: dict[str, object] = {}

        def _validate(self, **kwargs):
            captured_kwargs.update(kwargs)
            return type("_Validation", (), {"warnings": []})()

        monkeypatch.setattr(
            "cli.opsmender.ProviderRegistry.validate_model_config",
            _validate,
        )
        prompts_seen: list[str] = []
        answers = iter(["opsmender-prod", "us-central1"])

        def _fake_input(prompt=""):
            prompts_seen.append(prompt)
            return next(answers)

        monkeypatch.setattr("builtins.input", _fake_input)

        with pytest.raises(SystemExit) as exc_info:
            main(
                [
                    "--config",
                    cfg_path,
                    "config",
                    "model",
                    "bootstrap",
                    "--provider",
                    "vertex_ai",
                    "--model-id",
                    "google/gemini-2.5-flash",
                ]
            )

        assert exc_info.value.code == 0
        assert captured_kwargs["provider_meta"] == {
            "project": "opsmender-prod",
            "location": "us-central1",
        }
        prompt_blob = " ".join(prompts_seen)
        assert "GCP project ID" in prompt_blob
        assert "GCP location" in prompt_blob

    def test_model_bootstrap_lmstudio_asks_only_for_the_model(
        self, tmp_path, capsys, monkeypatch
    ):
        """LM Studio needs no key and knows its local address, so bootstrap
        asks for the provider and the model and nothing else."""
        cfg_path = _write_cfg(tmp_path)
        db_path = tmp_path / "opsmender.db"
        database_url = f"sqlite+aiosqlite:///{db_path}"
        _create_sqlite_schema(database_url)
        monkeypatch.setenv("OPSMENDER_DATABASE_URL", database_url)
        captured_kwargs: dict[str, object] = {}

        def _validate(self, **kwargs):
            captured_kwargs.update(kwargs)
            return type("_Validation", (), {"warnings": []})()

        monkeypatch.setattr(
            "cli.opsmender.ProviderRegistry.validate_model_config",
            _validate,
        )
        prompts_seen: list[str] = []
        answers = iter(["lmstudio", ""])

        def _fake_input(prompt=""):
            prompts_seen.append(prompt)
            return next(answers)

        monkeypatch.setattr("builtins.input", _fake_input)

        with pytest.raises(SystemExit) as exc_info:
            main(["--config", cfg_path, "config", "model", "bootstrap"])

        assert exc_info.value.code == 0
        assert len(prompts_seen) == 2
        assert "/lmstudio/" in prompts_seen[0]
        assert prompts_seen[1] == "Model ID or deployment name [openai/gpt-oss-20b]: "
        assert captured_kwargs["provider"] == "lmstudio"
        assert captured_kwargs["model_id"] == "openai/gpt-oss-20b"
        assert captured_kwargs["base_url"] is None
        assert captured_kwargs["api_key_env_var"] is None

    def test_model_bootstrap_json_output(self, tmp_path, capsys, monkeypatch):
        cfg_path = _write_cfg(tmp_path)
        db_path = tmp_path / "opsmender.db"
        database_url = f"sqlite+aiosqlite:///{db_path}"
        _create_sqlite_schema(database_url)
        monkeypatch.setenv("OPSMENDER_DATABASE_URL", database_url)
        monkeypatch.setattr(
            "cli.opsmender.ProviderRegistry.validate_model_config",
            lambda self, **kwargs: type(
                "_Validation",
                (),
                {
                    "warnings": [
                        type(
                            "_Warning",
                            (),
                            {
                                "code": "provider_unverified",
                                "message": "Could not verify provider connectivity.",
                            },
                        )()
                    ]
                },
            )(),
        )
        monkeypatch.setattr(
            "builtins.input",
            lambda prompt="": (_ for _ in ()).throw(
                AssertionError("flag-driven bootstrap should not prompt")
            ),
        )

        with pytest.raises(SystemExit) as exc_info:
            main(
                [
                    "--config",
                    cfg_path,
                    "config",
                    "model",
                    "bootstrap",
                    "--provider",
                    "openai",
                    "--model-id",
                    "gpt-5-custom",
                    "--api-key-env-var",
                    "OPENAI_API_KEY",
                    "--name",
                    "primary-manual",
                    "--json",
                ]
            )

        assert exc_info.value.code == 0
        data = json.loads(capsys.readouterr().out)
        assert data["config"]["name"] == "primary-manual"
        assert data["config"]["provider"] == "openai"
        assert data["config"]["model_id"] == "gpt-5-custom"
        assert data["config"]["is_default"] is True
        assert data["warnings"][0]["code"] == "provider_unverified"
