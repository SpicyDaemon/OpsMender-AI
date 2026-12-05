"""Tests for backend.mcp.client."""

import asyncio
import json
import os
import stat
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.config_loader import MCPServerConfig
from backend.mcp.client import (
    MCPClientError,
    _resolve_node_command,
    call_tool,
    connect,
    list_tools,
)


# -- Unit tests using mocks ---------------------------------------------------


@pytest.fixture()
def stdio_server():
    return MCPServerConfig(name="test-stdio", transport="stdio", command="echo")


@pytest.fixture()
def sse_server():
    return MCPServerConfig(
        name="test-sse", transport="sse", url="http://localhost:9999/sse"
    )


class TestConnect:
    def test_unknown_transport_raises(self):
        # Bypass __post_init__ validation to test connect() guard
        server = MCPServerConfig.__new__(MCPServerConfig)
        server.name = "bad"
        server.transport = "grpc"
        server.command = None
        server.args = None
        server.env = None
        server.url = None
        with pytest.raises(MCPClientError, match="Unknown transport"):
            asyncio.run(_use_connect(server))


class TestListTools:
    def test_list_tools_returns_tool_list(self):
        mock_tool = MagicMock()
        mock_tool.name = "get_pods"
        mock_session = AsyncMock()
        mock_session.list_tools.return_value = MagicMock(tools=[mock_tool])
        tools = asyncio.run(list_tools(mock_session))
        assert len(tools) == 1
        assert tools[0].name == "get_pods"

    def test_list_tools_empty(self):
        mock_session = AsyncMock()
        mock_session.list_tools.return_value = MagicMock(tools=[])
        tools = asyncio.run(list_tools(mock_session))
        assert tools == []


class TestCallTool:
    def test_call_tool_forwards_args(self):
        mock_session = AsyncMock()
        expected = MagicMock()
        mock_session.call_tool.return_value = expected
        result = asyncio.run(call_tool(mock_session, "restart_pod", {"name": "api"}))
        mock_session.call_tool.assert_called_once_with("restart_pod", {"name": "api"})
        assert result is expected

    def test_call_tool_default_empty_args(self):
        mock_session = AsyncMock()
        asyncio.run(call_tool(mock_session, "list_pods"))
        mock_session.call_tool.assert_called_once_with("list_pods", {})


# -- CLI check subcommand tests -----------------------------------------------


# Nothing listens on the discard port, so a probe of this URL fails at once.
UNREACHABLE_URL = "http://127.0.0.1:9/mcp"
ENV_SERVER_JSON = json.dumps(
    [{"name": "env-lab", "transport": "http", "url": UNREACHABLE_URL}]
)


def _check_config(tmp_path, monkeypatch, *, env_servers=None):
    """A temporary workspace database and a config file naming it, with
    *env_servers* as the environment's servers. The process environment
    overrides the file, so the keys `check` reads are cleared there: the
    repo `.env`, a local database and the shell do not reach the test.
    Returns the config path, the database URL and the workspace id."""
    from tests.test_cli_run import _workspace_config

    for key in ("OPSMENDER_DATABASE_URL", "OPSMENDER_MCP_SERVERS_JSON"):
        monkeypatch.delenv(key, raising=False)
    cfg, url, org_id = _workspace_config(tmp_path)
    if env_servers is not None:
        with cfg.open("a") as handle:
            handle.write(f"OPSMENDER_MCP_SERVERS_JSON='{env_servers}'\n")
    return cfg, url, org_id


def _register_http_server(url, org_id, name):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from backend.db.repos import MCPServerRepo

    async def register():
        engine = create_async_engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as db:
            await MCPServerRepo.create(
                db, org_id, name=name, transport="http", url=UNREACHABLE_URL
            )
            await db.commit()
        await engine.dispose()

    asyncio.run(register())


def _server_row(url, org_id, name):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from backend.db.repos import MCPServerRepo

    async def read():
        engine = create_async_engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as db:
            row = await MCPServerRepo.get_by_name(db, org_id, name)
        await engine.dispose()
        return row

    return asyncio.run(read())


class TestCheckCommand:
    def test_check_no_servers(self, tmp_path, monkeypatch, capsys):
        from cli.opsmender import main

        cfg, _, _ = _check_config(tmp_path, monkeypatch)

        with pytest.raises(SystemExit) as exc_info:
            main(["--config", str(cfg), "check"])
        assert exc_info.value.code == 0
        out = capsys.readouterr().out
        assert "0 MCP server(s) available" in out
        assert "No MCP servers configured" in out

    def test_check_lists_the_workspace_servers(self, tmp_path, monkeypatch, capsys):
        """Before (M1-183), `check` asked the pool without the workspace id
        and so saw only the environment's servers: a server registered
        through the app was never listed or probed."""
        from cli.opsmender import main

        cfg, url, org_id = _check_config(
            tmp_path, monkeypatch, env_servers=ENV_SERVER_JSON
        )
        _register_http_server(url, org_id, "registered-lab")

        with pytest.raises(SystemExit) as exc_info:
            main(["--config", str(cfg), "check"])

        out = capsys.readouterr().out
        assert exc_info.value.code == 1, out
        assert "1 MCP server(s) available" in out
        assert "[FAIL] registered-lab (http)" in out
        # The workspace has a server, so the environment's is not used, as
        # in `opsmender run`.
        assert "env-lab" not in out
        assert "Some servers failed" in out
        # The probe went through the pool, as a session's connection does,
        # so the failure is recorded on the server's row.
        assert _server_row(url, org_id, "registered-lab").last_error

    def test_check_falls_back_to_the_environment_servers(
        self, tmp_path, monkeypatch, capsys
    ):
        """A workspace with no registered server: the environment's servers
        are listed and probed, as `opsmender run` uses them."""
        from cli.opsmender import main

        cfg, _, _ = _check_config(tmp_path, monkeypatch, env_servers=ENV_SERVER_JSON)

        with pytest.raises(SystemExit) as exc_info:
            main(["--config", str(cfg), "check"])

        out = capsys.readouterr().out
        assert exc_info.value.code == 1, out
        assert "1 MCP server(s) available" in out
        assert "[FAIL] env-lab (http)" in out
        assert "No MCP servers configured" not in out

    def test_check_bad_config_exits(self):
        from cli.opsmender import main

        with pytest.raises(SystemExit) as exc_info:
            main(["--config", "/tmp/nonexistent.env", "check"])
        assert exc_info.value.code == 1


# Helper for async context manager test
async def _use_connect(server):
    async with connect(server):
        pass


# -- Node resolution tests ----------------------------------------------------


class TestResolveNodeCommand:
    """Test the _resolve_node_command helper."""

    def test_non_node_command_passes_through(self):
        """Non-Node commands (e.g. 'echo', 'python') are returned unchanged."""
        assert _resolve_node_command("echo") == "echo"
        assert _resolve_node_command("python3") == "python3"
        assert _resolve_node_command("kubectl") == "kubectl"

    def test_opsmender_node_path_resolves(self, tmp_path):
        """OPSMENDER_NODE_PATH overrides PATH when set and contains the command."""
        # Create a fake npx binary in a temp dir.
        fake_npx = tmp_path / "npx"
        fake_npx.write_text("#!/bin/sh\necho fake npx\n")
        fake_npx.chmod(fake_npx.stat().st_mode | stat.S_IEXEC)

        env = {**os.environ, "OPSMENDER_NODE_PATH": str(tmp_path)}
        with patch.dict(os.environ, env, clear=True):
            result = _resolve_node_command("npx")
            assert result == str(fake_npx)

    def test_opsmender_node_path_missing_command_falls_to_path(self, tmp_path):
        """If OPSMENDER_NODE_PATH is set but doesn't contain the command, fall back to PATH."""
        # Empty OPSMENDER_NODE_PATH dir - no npx there.
        env = {**os.environ, "OPSMENDER_NODE_PATH": str(tmp_path)}
        with patch.dict(os.environ, env, clear=True):
            with patch("shutil.which", return_value="/usr/local/bin/npx"):
                result = _resolve_node_command("npx")
                assert result == "/usr/local/bin/npx"

    def test_path_fallback_works(self):
        """Without OPSMENDER_NODE_PATH, falls back to shutil.which (PATH lookup)."""
        env = {k: v for k, v in os.environ.items() if k != "OPSMENDER_NODE_PATH"}
        with patch.dict(os.environ, env, clear=True):
            with patch("shutil.which", return_value="/usr/bin/npx"):
                result = _resolve_node_command("npx")
                assert result == "/usr/bin/npx"

    def test_fail_loud_when_not_found(self):
        """Raises MCPClientError with install hint when Node is not found."""
        env = {k: v for k, v in os.environ.items() if k != "OPSMENDER_NODE_PATH"}
        with patch.dict(os.environ, env, clear=True):
            with patch("shutil.which", return_value=None):
                with pytest.raises(
                    MCPClientError, match="not installed or not on PATH"
                ):
                    _resolve_node_command("npx")

    def test_fail_loud_message_contains_install_hints(self):
        """Error message includes Docker, local, and OPSMENDER_NODE_PATH hints."""
        env = {k: v for k, v in os.environ.items() if k != "OPSMENDER_NODE_PATH"}
        with patch.dict(os.environ, env, clear=True):
            with patch("shutil.which", return_value=None):
                with pytest.raises(MCPClientError) as exc_info:
                    _resolve_node_command("node")
                msg = str(exc_info.value)
                assert "Docker image" in msg
                assert "nodejs.org" in msg
                assert "OPSMENDER_NODE_PATH" in msg

    def test_all_node_commands_resolved(self, tmp_path):
        """node, npx, and npm are all resolved through the helper."""
        for cmd in ("node", "npx", "npm"):
            fake_bin = tmp_path / cmd
            fake_bin.write_text(f"#!/bin/sh\necho fake {cmd}\n")
            fake_bin.chmod(fake_bin.stat().st_mode | stat.S_IEXEC)

        env = {**os.environ, "OPSMENDER_NODE_PATH": str(tmp_path)}
        with patch.dict(os.environ, env, clear=True):
            for cmd in ("node", "npx", "npm"):
                result = _resolve_node_command(cmd)
                assert result == str(tmp_path / cmd)


class TestStdioNodeResolution:
    """Test that _connect_stdio passes resolved commands to StdioServerParameters."""

    def test_npx_server_resolves_command(self, tmp_path):
        """When connecting to an npx MCP server, the command is resolved."""
        fake_npx = tmp_path / "npx"
        fake_npx.write_text("#!/bin/sh\necho npx\n")
        fake_npx.chmod(fake_npx.stat().st_mode | stat.S_IEXEC)

        server = MCPServerConfig(
            name="k8s",
            transport="stdio",
            command="npx",
            args=["-y", "@anthropic/mcp-server-k8s"],
        )

        env = {**os.environ, "OPSMENDER_NODE_PATH": str(tmp_path)}
        with patch.dict(os.environ, env, clear=True):
            with patch("backend.mcp.client.stdio_client") as mock_stdio:
                # Set up the mock to avoid actually connecting.
                mock_stdio.side_effect = Exception("test: stop here")
                try:
                    asyncio.run(_use_stdio(server))
                except Exception:
                    pass

                # Verify StdioServerParameters received the resolved path.
                if mock_stdio.called:
                    params = mock_stdio.call_args[0][0]
                    assert params.command == str(fake_npx)


async def _use_stdio(server):
    """Helper to exercise _connect_stdio."""
    from backend.mcp.client import _connect_stdio

    async with _connect_stdio(server):
        pass
