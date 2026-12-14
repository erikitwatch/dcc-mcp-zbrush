"""The sidecar CLI resolves the socket endpoint from the environment."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from dcc_mcp_zbrush import cli


@pytest.fixture
def started(monkeypatch):
    """Run ``cli.main`` without a server and capture what ``start_server`` received."""
    for name in ("DCC_MCP_ZBRUSH_SOCKET_HOST", "DCC_MCP_ZBRUSH_SOCKET_PORT"):
        monkeypatch.delenv(name, raising=False)
    start_server = MagicMock(return_value=SimpleNamespace(mode="sidecar", mcp_url="http://x/mcp", host_dispatcher=None))
    monkeypatch.setattr(cli, "start_server", start_server)
    monkeypatch.setattr(cli, "stop_server", MagicMock())

    def interrupt(_seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.time, "sleep", interrupt)
    return start_server


def _endpoint(start_server) -> tuple[str, int]:
    kwargs = start_server.call_args.kwargs
    return kwargs["socket_host"], kwargs["socket_port"]


def test_defaults_when_nothing_is_set(started) -> None:
    cli.main([])

    assert _endpoint(started) == ("127.0.0.1", 9876)


def test_environment_sets_the_endpoint(started, monkeypatch) -> None:
    monkeypatch.setenv("DCC_MCP_ZBRUSH_SOCKET_HOST", "127.0.0.2")
    monkeypatch.setenv("DCC_MCP_ZBRUSH_SOCKET_PORT", "9911")

    cli.main([])

    assert _endpoint(started) == ("127.0.0.2", 9911)


def test_explicit_arguments_beat_the_environment(started, monkeypatch) -> None:
    monkeypatch.setenv("DCC_MCP_ZBRUSH_SOCKET_HOST", "127.0.0.2")
    monkeypatch.setenv("DCC_MCP_ZBRUSH_SOCKET_PORT", "9911")

    cli.main(["--socket-host", "localhost", "--socket-port", "9000"])

    assert _endpoint(started) == ("localhost", 9000)


def test_each_argument_wins_independently(started, monkeypatch) -> None:
    monkeypatch.setenv("DCC_MCP_ZBRUSH_SOCKET_HOST", "127.0.0.2")
    monkeypatch.setenv("DCC_MCP_ZBRUSH_SOCKET_PORT", "9911")

    cli.main(["--socket-port", "9000"])

    assert _endpoint(started) == ("127.0.0.2", 9000)


def test_invalid_port_in_the_environment_falls_back_to_the_default(started, monkeypatch) -> None:
    monkeypatch.setenv("DCC_MCP_ZBRUSH_SOCKET_PORT", "not-a-port")

    cli.main([])

    assert _endpoint(started) == ("127.0.0.1", 9876)


def _lifecycle_request(monkeypatch, *args: str):
    from dcc_mcp_zbrush import install_lifecycle

    run = MagicMock(return_value={"status": "ok", "reason": "", "next_steps": [], "exit_code": 0})
    monkeypatch.setattr(install_lifecycle, "run_lifecycle", run)
    cli.main(["status", *args])
    return run.call_args.args[0]


def test_lifecycle_commands_use_the_environment_endpoint(monkeypatch) -> None:
    monkeypatch.setenv("DCC_MCP_ZBRUSH_SOCKET_HOST", "127.0.0.2")
    monkeypatch.setenv("DCC_MCP_ZBRUSH_SOCKET_PORT", "9911")

    request = _lifecycle_request(monkeypatch)

    assert (request.socket_host, request.socket_port) == ("127.0.0.2", 9911)


def test_lifecycle_arguments_beat_the_environment(monkeypatch) -> None:
    monkeypatch.setenv("DCC_MCP_ZBRUSH_SOCKET_PORT", "9911")

    request = _lifecycle_request(monkeypatch, "--socket-port", "9000")

    assert (request.socket_host, request.socket_port) == ("127.0.0.1", 9000)
