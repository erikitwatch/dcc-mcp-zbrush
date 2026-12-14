"""SocketBridge — TCP JSON bridge to a ZBrush in-process plugin.

Use sidecar mode when the MCP server runs outside ZBrush and forwards tool
calls to ``bridge/plugin/mcp_socket_bridge.py`` running inside ZBrush.
"""

from __future__ import annotations

import json
import logging
import socket
import time
from typing import Any, Dict, Optional, Tuple

from dcc_mcp_zbrush import _env

logger = logging.getLogger(__name__)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 9876
DEFAULT_TIMEOUT_SEC = 610.0
# Client wait beyond a caller-supplied host budget, so the plugin's own
# timeout reply arrives before the socket gives up.
CLIENT_TIMEOUT_MARGIN_SEC = 10.0
PING_TIMEOUT_SEC = 3.0

# Busy retries. ZBrush services one SDK request at a time, so a concurrent call
# is refused rather than failed. Waiting it out is what makes the -32001
# "retryable" marker true; without this the marker is only a promise.
DEFAULT_BUSY_RETRIES = 3
DEFAULT_BUSY_BACKOFF_SEC = 0.25
DEFAULT_BUSY_BACKOFF_MAX_SEC = 2.0

STATUS_READY = "ready"
STATUS_BUSY = "busy"
STATUS_BLOCKED = "blocked"
STATUS_UNREACHABLE = "unreachable"

# Nothing listening on the port: a missing or dead plugin, not a blocked
# main thread. Distinguishing these keeps troubleshooting pointed the right way.
_UNREACHABLE_ERRORS = (ConnectionRefusedError, ConnectionResetError)

_BLOCKED_DETAIL = (
    "ZBrush is not executing Python: the main thread is inside a native call "
    "and no bridge request can be serviced. An open ZBrush Note has this "
    "signature, but so does any long native operation, so this is not proof "
    "of a dialog."
)


class ZBrushBridgeError(RuntimeError):
    """Raised when a bridge RPC call fails."""

    def __init__(
        self,
        message: str,
        *,
        code: Optional[int] = None,
        data: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.data = dict(data or {})


class ZBrushBlockedError(RuntimeError):
    """Raised when ZBrush does not answer a ping within the probe timeout.

    Carries the ``probe()`` verdict in :attr:`detail` so callers can report the
    classification without re-parsing the message.
    """

    def __init__(self, message: str, *, detail: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.detail = dict(detail or {})


class ZBrushNotAvailableError(ConnectionError):
    """Raised when the ZBrush socket plugin is not reachable."""


class _AckTimeout(TimeoutError):
    """The plugin did not acknowledge a submitted request in time."""


# ``_send`` marks any exception raised *after* the TCP connection is established
# (i.e. during sendall/recv). At that point the request may already be on the
# wire, so the host may be running it and the outcome is unknown. A failure from
# ``socket.create_connection`` (before a single byte is sent) is left unmarked,
# so callers can still diagnose "not submitted / nothing listening" correctly.
# The stage is recorded on the exception itself, so no inference from the
# exception's type is needed and ``probe()`` and ``_call_once`` stay in sync.
_POST_CONNECT_STAGE = "_zbrush_post_connect"


def _mark_post_connect(exc: BaseException) -> None:
    try:
        setattr(exc, _POST_CONNECT_STAGE, True)
    except Exception:  # pragma: no cover - exotic exception without __dict__
        pass


def _is_post_connect(exc: BaseException) -> bool:
    return bool(getattr(exc, _POST_CONNECT_STAGE, False))


def _recv_line(sock: socket.socket, pending: bytes) -> Tuple[bytes, bytes]:
    while b"\n" not in pending:
        part = sock.recv(65536)
        if not part:
            break
        pending += part
    line, _sep, rest = pending.partition(b"\n")
    return line, rest


def _is_ack(line: bytes) -> bool:
    try:
        message = json.loads(line.decode("utf-8"))
    except ValueError:
        return False
    return isinstance(message, dict) and message.get("ack") is True and not ({"result", "error"} & message.keys())


class SocketBridge:
    """Minimal TCP JSON-RPC client for the ZBrush MCP socket plugin."""

    def __init__(
        self,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        timeout: float = DEFAULT_TIMEOUT_SEC,
        busy_retries: int = DEFAULT_BUSY_RETRIES,
        busy_backoff_sec: float = DEFAULT_BUSY_BACKOFF_SEC,
        busy_backoff_max_sec: float = DEFAULT_BUSY_BACKOFF_MAX_SEC,
        ack_timeout: Optional[float] = None,
    ) -> None:
        self._host = host
        self._port = port
        self._timeout = timeout
        self._busy_retries = max(0, int(busy_retries))
        self._busy_backoff_sec = max(0.0, float(busy_backoff_sec))
        self._busy_backoff_max_sec = max(self._busy_backoff_sec, float(busy_backoff_max_sec))
        self._ack_timeout = _env.resolve_ack_timeout(ack_timeout)
        # Learned from ping: only a plugin that advertises acks is held to the
        # short acknowledgement deadline, so an older plugin keeps working.
        self._ack_supported = False
        self._connected = False

    @property
    def endpoint(self) -> str:
        return f"{self._host}:{self._port}"

    def connect(self) -> None:
        try:
            verdict = self.probe()
            if verdict["status"] == STATUS_BLOCKED:
                raise ZBrushBlockedError(verdict["message"], detail=verdict)
            if verdict["status"] == STATUS_UNREACHABLE:
                raise ZBrushNotAvailableError(
                    f"No ZBrush socket plugin listening at {self.endpoint}: {verdict.get('error')}"
                )
            self._connected = True
            logger.info("SocketBridge connected to %s", self.endpoint)
        except (ZBrushBlockedError, ZBrushNotAvailableError):
            raise
        except Exception as exc:
            raise ZBrushNotAvailableError(f"Cannot connect to ZBrush socket plugin at {self.endpoint}: {exc}") from exc

    def probe(self, timeout: float = PING_TIMEOUT_SEC) -> Dict[str, Any]:
        """Classify ZBrush's ability to service a request right now.

        Pings with a short timeout instead of waiting out the full request
        timeout, so a stalled host surfaces as an explicit verdict rather than a
        silent hang. Returns one of:

        * ``ready``       — answered, idle.
        * ``busy``        — answered, a request is in flight. Servable.
        * ``blocked``     — TCP reached a listening plugin but no answer arrived
          within ``timeout``; the main thread is inside a native call.
        * ``unreachable`` — nothing is listening. This is a plugin/installation
          problem, not a blocked main thread, and must not be reported as one.
        """
        payload = {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {}}
        try:
            raw = self._send(json.dumps(payload).encode("utf-8"), timeout=timeout)
            message = json.loads(raw.decode("utf-8"))
        except _UNREACHABLE_ERRORS as exc:
            # A reset *after* the connection was accepted means the plugin is
            # present but the main thread did not answer. Report blocked, not
            # "nothing is listening": both must never invite an automatic retry.
            if _is_post_connect(exc):
                return {
                    "status": STATUS_BLOCKED,
                    "message": _BLOCKED_DETAIL,
                    "endpoint": self.endpoint,
                    "timeout_sec": timeout,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            return {
                "status": STATUS_UNREACHABLE,
                "message": (
                    f"No ZBrush socket plugin is listening at {self.endpoint}. "
                    "Install bridge/plugin/mcp_socket_bridge.py in ZBrush and restart."
                ),
                "endpoint": self.endpoint,
                "timeout_sec": timeout,
                "error": f"{type(exc).__name__}: {exc}",
            }
        except (TimeoutError, socket.timeout, json.JSONDecodeError, ZBrushBridgeError) as exc:
            return {
                "status": STATUS_BLOCKED,
                "message": _BLOCKED_DETAIL,
                "endpoint": self.endpoint,
                "timeout_sec": timeout,
                "error": f"{type(exc).__name__}: {exc}",
            }
        except OSError as exc:
            return {
                "status": STATUS_BLOCKED,
                "message": _BLOCKED_DETAIL,
                "endpoint": self.endpoint,
                "timeout_sec": timeout,
                "error": f"{type(exc).__name__}: {exc}",
            }

        result = message.get("result")
        if not isinstance(result, dict):
            return {
                "status": STATUS_BLOCKED,
                "message": _BLOCKED_DETAIL,
                "endpoint": self.endpoint,
                "timeout_sec": timeout,
                "error": f"Unexpected ping result: {result!r}",
            }

        self._ack_supported = bool(result.get("ack"))
        busy = bool(result.get("busy"))
        active_method = result.get("active_method")
        if busy:
            return {
                "status": STATUS_BUSY,
                "message": f"ZBrush is servicing {active_method or 'a request'}",
                "endpoint": self.endpoint,
                "active_method": active_method,
                "timeout_sec": timeout,
            }
        return {
            "status": STATUS_READY,
            "message": "ZBrush is idle and can service requests",
            "endpoint": self.endpoint,
            "active_method": None,
            "timeout_sec": timeout,
        }

    def disconnect(self) -> None:
        self._connected = False

    def is_connected(self) -> bool:
        return self._connected

    def call(self, method: str, timeout: Optional[float] = None, **params: Any) -> Any:
        """Send one RPC and return its result, waiting out a busy host.

        ``timeout`` raises the host budget in seconds for a long operation; it
        defaults to the bridge timeout.

        ZBrush services one SDK request at a time, so a concurrent call is
        refused with ``-32001`` and marked retryable. Retrying here is what
        makes that marker true: callers see a queued call instead of a failure.
        """
        attempts = self._busy_retries + 1
        for attempt in range(attempts):
            try:
                return self._call_once(method, timeout=timeout, **params)
            except ZBrushBridgeError as exc:
                if not self._is_retryable_busy(exc) or attempt == attempts - 1:
                    raise
                self._sleep_before_retry(attempt)
        raise AssertionError("unreachable")  # pragma: no cover

    def _call_once(self, method: str, timeout: Optional[float] = None, **params: Any) -> Any:
        payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        wait = self._timeout if timeout is None else float(timeout) + CLIENT_TIMEOUT_MARGIN_SEC
        # Carry the caller's wall-clock deadline across a delayed TCP accept. The
        # plugin drops requests already expired in the kernel backlog before the
        # main-thread pump starts host work; older plugins ignore this field.
        submitted = method != "ping"
        ack_timeout = self._ack_timeout if submitted and self._ack_supported else None
        if submitted:
            payload["deadline_unix_ms"] = (time.time() + wait) * 1000
            if timeout is not None:
                payload["timeout_sec"] = float(timeout)
        if ack_timeout is not None:
            # A plugin that reads this request after the acknowledgement window
            # drops it, so an unacknowledged request can never run later.
            payload["admit_by_unix_ms"] = (time.time() + ack_timeout) * 1000

        def unknown_outcome(reason: str) -> ZBrushBridgeError:
            # Once a real method is on the wire the host may already be running
            # it. A lost or malformed reply leaves the outcome unknown: replaying
            # a possibly side-effecting call is unsafe, so mark -32002 explicitly
            # non-retryable with execution_state=unknown.
            return ZBrushBridgeError(
                f"Lost or invalid ZBrush response after submitting {method}: {reason}. "
                "The outcome is unknown; inspect ZBrush before retrying.",
                code=-32002,
                data={"retryable": False, "execution_state": "unknown", "active_method": method},
            )

        try:
            send_options: Dict[str, float] = {}
            if timeout is not None:
                send_options["timeout"] = wait
            if ack_timeout is not None:
                send_options["ack_timeout"] = ack_timeout
            raw = self._send(json.dumps(payload).encode("utf-8"), **send_options)
        except _AckTimeout as exc:
            # The plugin never read the request, so nothing reached ZBrush's
            # main thread and the call is safe to replay once the block clears.
            self._connected = False
            raise ZBrushBlockedError(
                f"ZBrush did not acknowledge {method} within {ack_timeout:g}s. {_BLOCKED_DETAIL}",
                detail={
                    "status": STATUS_BLOCKED,
                    "message": _BLOCKED_DETAIL,
                    "endpoint": self.endpoint,
                    "timeout_sec": ack_timeout,
                    "active_method": method,
                    "retryable": True,
                    "request_executed": False,
                },
            ) from exc
        except (TimeoutError, socket.timeout) as exc:
            # The host stopped answering (or a dialog/native call holds it) after
            # the request was sent: its work may still be in flight.
            self._connected = False
            if submitted:
                raise unknown_outcome(f"{type(exc).__name__}: {exc}") from exc
            raise
        except OSError as exc:
            # A failure *before* the connection is established proves no byte
            # reached the host: keep it bare so #95's transport bookkeeping and
            # the "unreachable / nothing listening" diagnosis stay intact. But
            # once connected, the request may already be on the wire (sendall
            # can even partially send), so any OSError during send/recv means
            # the host may be running it. Classify that as an unknown,
            # non-retryable outcome instead of a bare "try again" error.
            self._connected = False
            if submitted and _is_post_connect(exc):
                raise unknown_outcome(f"{type(exc).__name__}: {exc}") from exc
            raise
        try:
            message = json.loads(raw.decode("utf-8"))
            if not isinstance(message, dict) or not ({"result", "error"} & message.keys()):
                raise ValueError(f"not a JSON-RPC object: {raw!r}")
        except ValueError as exc:  # JSONDecodeError / UnicodeDecodeError / guard
            # EOF, truncated, invalid UTF-8, or a non-object reply: the host got
            # the request but we cannot tell whether it ran. Unknown outcome.
            if submitted:
                raise unknown_outcome(str(exc)) from exc
            raise ZBrushBridgeError(f"Invalid JSON from ZBrush plugin: {raw!r}") from exc

        if "error" in message:
            err = message["error"]
            if not isinstance(err, dict):
                raise ZBrushBridgeError(str(err))
            raise ZBrushBridgeError(
                str(err.get("message", err)),
                code=err.get("code") if isinstance(err.get("code"), int) else None,
                data=err.get("data") if isinstance(err.get("data"), dict) else None,
            )
        return message.get("result")

    def _is_retryable_busy(self, exc: ZBrushBridgeError) -> bool:
        """True only for a refused-but-servable host.

        A ``blocked`` host is inside a native call and cannot be waited out, so
        it must never be retried: the hard constraint is that blocked verdicts
        are reported, not retried blind.
        """
        return exc.code == -32001 and bool((exc.data or {}).get("retryable"))

    def _sleep_before_retry(self, attempt: int) -> None:
        delay = min(self._busy_backoff_sec * (2**attempt), self._busy_backoff_max_sec)
        if delay > 0:
            time.sleep(delay)

    def execute_python(self, code: str, context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        result = self.call("execute_python", code=code, context=context or {})
        if not isinstance(result, dict):
            raise ZBrushBridgeError(f"Unexpected execute_python result: {result!r}")
        return result

    def get_session_info(self) -> Dict[str, Any]:
        result = self.call("get_session_info")
        if not isinstance(result, dict):
            raise ZBrushBridgeError(f"Unexpected get_session_info result: {result!r}")
        return result

    def get_scene_info(self) -> Dict[str, Any]:
        result = self.call("get_scene_info")
        if not isinstance(result, dict):
            raise ZBrushBridgeError(f"Unexpected get_scene_info result: {result!r}")
        return result

    def _send(
        self,
        data: bytes,
        timeout: Optional[float] = None,
        ack_timeout: Optional[float] = None,
    ) -> bytes:
        # The timeout is a parameter, never instance state: probes and normal
        # calls run concurrently, and temporarily rewriting self._timeout would
        # let one path hand the other a 3-second deadline (or leak it for good).
        #
        # Keep connect() outside the guarded block: a failure here proves no
        # byte reached the host. Everything from sendall onward is *on the
        # wire*; any exception there is marked so _call_once()/probe() can
        # treat the request as possibly submitted instead of guessing by type.
        #
        # With ``ack_timeout`` the first reply line is an acknowledgement that
        # the plugin read the request. It is awaited briefly, then the result is
        # awaited for the full timeout. A first line that is already a result
        # comes from a plugin that does not acknowledge, and is returned as is.
        full_timeout = self._timeout if timeout is None else timeout
        sock = socket.create_connection((self._host, self._port), timeout=full_timeout)
        with sock:
            try:
                sock.sendall(data + b"\n")
                if ack_timeout is not None:
                    sock.settimeout(ack_timeout)
                try:
                    line, rest = _recv_line(sock, b"")
                except (TimeoutError, socket.timeout) as exc:
                    if ack_timeout is not None:
                        raise _AckTimeout(str(exc)) from exc
                    raise
                if ack_timeout is not None and _is_ack(line):
                    sock.settimeout(full_timeout)
                    line, _rest = _recv_line(sock, rest)
            except Exception as exc:
                _mark_post_connect(exc)
                raise
        return line

    def __enter__(self) -> "SocketBridge":
        self.connect()
        return self

    def __exit__(self, *args: Any) -> None:
        self.disconnect()


# Backward-compatible alias from the pre-alpha HTTP scaffold.
ZBrushBridge = SocketBridge
