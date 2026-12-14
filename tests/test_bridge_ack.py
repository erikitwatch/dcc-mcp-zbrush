"""Acknowledgement handshake: a blocked ZBrush fails fast instead of hanging a call."""

from __future__ import annotations

import json
import socket
import threading
import time
from contextlib import contextmanager
from typing import Callable, Iterator
from unittest.mock import MagicMock

import pytest

from dcc_mcp_zbrush.bridge import SocketBridge, ZBrushBlockedError
from tests.test_socket_bridge_plugin import _load_bridge_plugin

_ACK = b'{"jsonrpc": "2.0", "ack": true}\n'
_RESULT = b'{"jsonrpc": "2.0", "id": 1, "result": {"ok": true}}\n'


@contextmanager
def _server(handler: Callable[[socket.socket], None]) -> Iterator[int]:
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    listener.settimeout(5)
    stop = threading.Event()
    clients: list[socket.socket] = []

    def serve() -> None:
        while not stop.is_set():
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            clients.append(conn)
            threading.Thread(target=handler, args=(conn,), daemon=True).start()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield listener.getsockname()[1]
    finally:
        stop.set()
        listener.close()
        for conn in clients:
            conn.close()
        thread.join(timeout=2)


def _read_request(conn: socket.socket) -> dict:
    data = b""
    while b"\n" not in data:
        data += conn.recv(65536)
    return json.loads(data.split(b"\n", 1)[0])


def _bridge(port: int, **kwargs) -> SocketBridge:
    bridge = SocketBridge(port=port, timeout=5, ack_timeout=0.3, **kwargs)
    bridge._ack_supported = True
    return bridge


def test_silent_server_raises_blocked_within_the_ack_timeout() -> None:
    def never_reply(conn: socket.socket) -> None:
        _read_request(conn)
        time.sleep(5)

    with _server(never_reply) as port:
        bridge = _bridge(port)
        started = time.monotonic()
        with pytest.raises(ZBrushBlockedError) as caught:
            bridge.call("get_scene_info")
    assert time.monotonic() - started < 2
    assert caught.value.detail["status"] == "blocked"
    assert caught.value.detail["retryable"] is True
    assert caught.value.detail["request_executed"] is False
    assert bridge.is_connected() is False


def test_acknowledged_request_waits_for_the_result_beyond_the_ack_timeout() -> None:
    seen: list[dict] = []

    def ack_then_result(conn: socket.socket) -> None:
        seen.append(_read_request(conn))
        conn.sendall(_ACK)
        time.sleep(0.8)
        conn.sendall(_RESULT)

    with _server(ack_then_result) as port:
        assert _bridge(port).call("get_scene_info") == {"ok": True}
    assert seen[0]["method"] == "get_scene_info"
    assert seen[0]["admit_by_unix_ms"] < seen[0]["deadline_unix_ms"]


def test_result_and_ack_in_one_segment_are_both_consumed() -> None:
    def ack_and_result(conn: socket.socket) -> None:
        _read_request(conn)
        conn.sendall(_ACK + _RESULT)

    with _server(ack_and_result) as port:
        assert _bridge(port).call("get_scene_info") == {"ok": True}


def test_legacy_plugin_reply_without_ack_is_a_success() -> None:
    def legacy(conn: socket.socket) -> None:
        _read_request(conn)
        conn.sendall(_RESULT)

    with _server(legacy) as port:
        assert _bridge(port).call("get_scene_info") == {"ok": True}


def test_ack_is_not_awaited_until_the_plugin_advertises_it() -> None:
    seen: list[dict] = []

    def slow_legacy(conn: socket.socket) -> None:
        seen.append(_read_request(conn))
        time.sleep(0.6)
        conn.sendall(_RESULT)

    with _server(slow_legacy) as port:
        bridge = SocketBridge(port=port, timeout=5, ack_timeout=0.3)
        assert bridge.call("get_scene_info") == {"ok": True}
    assert "admit_by_unix_ms" not in seen[0]


def test_probe_records_whether_the_plugin_acknowledges(monkeypatch) -> None:
    bridge = SocketBridge()
    reply = {"result": {"ok": True, "busy": False, "active_method": None, "ack": True}}
    monkeypatch.setattr(bridge, "_send", lambda _data, **_kw: json.dumps(reply).encode())
    bridge.probe()
    assert bridge._ack_supported is True
    reply["result"].pop("ack")
    bridge.probe()
    assert bridge._ack_supported is False


def test_ack_timeout_comes_from_the_environment(monkeypatch) -> None:
    monkeypatch.setenv("DCC_MCP_ZBRUSH_ACK_TIMEOUT", "7.5")
    assert SocketBridge()._ack_timeout == 7.5
    monkeypatch.setenv("DCC_MCP_ZBRUSH_ACK_TIMEOUT", "nope")
    assert SocketBridge()._ack_timeout == 3.0
    assert SocketBridge(ack_timeout=1)._ack_timeout == 1.0


def _serve_through_plugin(plugin, request: dict) -> list[bytes]:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(2)
        with socket.create_connection(listener.getsockname(), timeout=2) as client:
            client.sendall(json.dumps(request).encode() + b"\n")
            conn, _ = listener.accept()
            plugin._serve_client(conn)
            data = b""
            while True:
                part = client.recv(65536)
                if not part:
                    break
                data += part
    return data.splitlines()


def test_plugin_acknowledges_only_requests_that_ask_for_it() -> None:
    plugin = _load_bridge_plugin()
    plugin._route_request = MagicMock(return_value={"jsonrpc": "2.0", "id": 1, "result": {"ok": True}})

    asked = _serve_through_plugin(
        plugin, {"id": 1, "method": "get_scene_info", "admit_by_unix_ms": (time.time() + 60) * 1000}
    )
    assert json.loads(asked[0])["ack"] is True
    assert json.loads(asked[1])["result"] == {"ok": True}

    legacy = _serve_through_plugin(plugin, {"id": 1, "method": "get_scene_info"})
    assert len(legacy) == 1
    assert "ack" not in json.loads(legacy[0])


def test_plugin_drops_a_request_read_after_the_ack_window() -> None:
    plugin = _load_bridge_plugin()
    route = MagicMock()
    plugin._route_request = route

    lines = _serve_through_plugin(
        plugin, {"id": 1, "method": "get_scene_info", "admit_by_unix_ms": (time.time() - 1) * 1000}
    )

    route.assert_not_called()
    assert json.loads(lines[-1])["error"]["code"] == -32004


def test_plugin_ping_advertises_acknowledgements() -> None:
    plugin = _load_bridge_plugin()
    assert plugin._handle_request({"id": 1, "method": "ping"})["result"]["ack"] is True


def test_call_timeout_extends_the_client_wait_and_is_sent_to_the_plugin() -> None:
    seen: list[dict] = []

    def reply(conn: socket.socket) -> None:
        seen.append(_read_request(conn))
        conn.sendall(_RESULT)

    with _server(reply) as port:
        bridge = SocketBridge(port=port, timeout=5)
        assert bridge.call("capture_turntable", timeout=1080) == {"ok": True}

    assert seen[0]["timeout_sec"] == 1080.0
    assert seen[0]["deadline_unix_ms"] > (time.time() + 1000) * 1000
    assert "timeout" not in seen[0]["params"]
