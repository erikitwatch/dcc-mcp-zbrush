"""Regression tests for the in-ZBrush socket bridge."""

from __future__ import annotations

import importlib.util
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock, call

import pytest


def _load_bridge_plugin() -> ModuleType:
    path = Path(__file__).parent.parent / "bridge" / "plugin" / "mcp_socket_bridge.py"
    spec = importlib.util.spec_from_file_location("mcp_socket_bridge_plugin", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_zbrush_sdk_requests_are_serialized() -> None:
    bridge = _load_bridge_plugin()
    state_lock = threading.Lock()
    active = 0
    max_active = 0

    def fake_get_scene_info() -> dict[str, int]:
        nonlocal active, max_active
        with state_lock:
            active += 1
            max_active = max(max_active, active)
        time.sleep(0.05)
        with state_lock:
            active -= 1
        return {"subtool_count": 1}

    bridge._get_scene_info = fake_get_scene_info
    payloads = [{"jsonrpc": "2.0", "id": request_id, "method": "get_scene_info"} for request_id in range(2)]

    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(bridge._handle_request, payloads))

    assert [response["id"] for response in responses] == [0, 1]
    assert max_active == 1


def test_socket_client_timeout_exceeds_host_request_timeout() -> None:
    from dcc_mcp_zbrush.bridge import DEFAULT_TIMEOUT_SEC

    bridge = _load_bridge_plugin()

    assert DEFAULT_TIMEOUT_SEC > bridge._REQUEST_TIMEOUT_SECONDS
    assert bridge._REQUEST_TIMEOUT_SECONDS == 600.0


def test_bridge_dispatches_zbrush_request_on_queue_drain_thread() -> None:
    bridge = _load_bridge_plugin()
    handler_threads: list[threading.Thread] = []

    def handle(payload: dict[str, object]) -> dict[str, object]:
        handler_threads.append(threading.current_thread())
        return {"id": payload["id"], "result": {"ok": True}}

    bridge._handle_request = handle
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(bridge._dispatch_request, {"id": 7})
        while bridge._REQUEST_QUEUE.empty():
            time.sleep(0.001)
        bridge._drain_request_queue()
        response = future.result(timeout=1)

    assert response == {"id": 7, "result": {"ok": True}}
    assert handler_threads == [threading.current_thread()]


def test_bridge_rejects_parallel_dispatch_instead_of_queueing_sdk_work() -> None:
    bridge = _load_bridge_plugin()
    bridge._REQUEST_TIMEOUT_SECONDS = 0.1
    bridge._handle_zbrush_request = lambda _method, _params, req_id: {"id": req_id, "result": {"ok": True}}

    with ThreadPoolExecutor(max_workers=1) as executor:
        first = executor.submit(bridge._dispatch_request, {"id": 1, "method": "execute_python"})
        while bridge._REQUEST_QUEUE.empty():
            time.sleep(0.001)

        status = bridge._route_request({"jsonrpc": "2.0", "id": 3, "method": "ping"})
        busy = bridge._dispatch_request({"id": 2, "method": "get_scene_info"})
        bridge._drain_request_queue()

        assert status["result"] == {"ok": True, "busy": True, "active_method": "execute_python", "ack": True}
        assert busy["error"]["code"] == -32001
        assert busy["error"]["data"]["retryable"] is True
        assert first.result(timeout=1) == {"id": 1, "result": {"ok": True}}


def test_bridge_ping_bypasses_main_thread_queue_and_reports_busy_state() -> None:
    bridge = _load_bridge_plugin()
    bridge._dispatch_request = MagicMock()

    response = bridge._route_request({"jsonrpc": "2.0", "id": 7, "method": "ping"})

    assert response["result"] == {"ok": True, "busy": False, "active_method": None, "ack": True}
    bridge._dispatch_request.assert_not_called()


def test_bridge_start_schedules_main_thread_pump_without_blocking(monkeypatch) -> None:
    bridge = _load_bridge_plugin()
    bridge_thread = MagicMock()
    bridge_thread.is_alive.return_value = True
    bridge._BRIDGE_THREAD = bridge_thread
    install_pump = MagicMock()
    monkeypatch.setattr(bridge, "_install_main_thread_pump", install_pump, raising=False)
    monkeypatch.setattr(
        bridge,
        "_run_main_thread_pump",
        MagicMock(side_effect=AssertionError("startup must return control to ZBrush")),
    )

    assert bridge._start_bridge("127.0.0.1", 9910) is bridge_thread
    install_pump.assert_called_once_with()


def test_windows_main_thread_timer_drains_requests(monkeypatch) -> None:
    import ctypes

    bridge = _load_bridge_plugin()
    drain = MagicMock()
    user32 = MagicMock()
    user32.SetTimer.return_value = 42
    monkeypatch.setattr(bridge, "_drain_request_queue", drain)
    monkeypatch.setattr(bridge.sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "WINFUNCTYPE", lambda *_args: lambda callback: callback, raising=False)
    monkeypatch.setattr(ctypes, "windll", MagicMock(user32=user32), raising=False)

    bridge._install_main_thread_pump()
    callback = user32.SetTimer.call_args.args[3]
    callback(None, 0, 42, 0)

    assert bridge._PUMP_TIMER_ID == 42
    assert bridge._PUMP_TIMER_CALLBACK is callback
    user32.SetTimer.assert_called_once_with(None, 0, 20, callback)
    drain.assert_called_once_with()


def test_bridge_bootstraps_when_loaded_by_zbrush(monkeypatch) -> None:
    """ZBrush plugin scanning does not guarantee a main module name."""
    bridge = _load_bridge_plugin()
    calls: list[object] = []
    bridge_thread = object()

    monkeypatch.setattr(bridge, "_running_in_zbrush", lambda: True)
    monkeypatch.setattr(bridge, "_install_menu", lambda: calls.append("menu") or True)
    monkeypatch.setattr(
        bridge,
        "_start_bridge",
        lambda host, port: calls.append(("bridge", host, port)) or bridge_thread,
    )
    monkeypatch.setenv("DCC_MCP_ZBRUSH_SOCKET_HOST", "127.0.0.1")
    monkeypatch.setenv("DCC_MCP_ZBRUSH_SOCKET_PORT", "9910")

    assert bridge.bootstrap_bridge() is bridge_thread
    assert calls == ["menu", ("bridge", "127.0.0.1", 9910)]


def test_bridge_bootstrap_continues_when_menu_registration_fails(monkeypatch) -> None:
    bridge = _load_bridge_plugin()
    bridge_thread = object()

    monkeypatch.setattr(bridge, "_running_in_zbrush", lambda: True)
    monkeypatch.setattr(bridge, "_install_menu", MagicMock(side_effect=RuntimeError("SDK rejected palette")))
    start_bridge = MagicMock(return_value=bridge_thread)
    monkeypatch.setattr(bridge, "_start_bridge", start_bridge)

    assert bridge.bootstrap_bridge() is bridge_thread
    start_bridge.assert_called_once()


def test_bridge_bootstrap_failure_is_captured_for_lifecycle_verify(monkeypatch, tmp_path: Path) -> None:
    bridge = _load_bridge_plugin()
    error_log = tmp_path / "bootstrap-errors.jsonl"
    monkeypatch.setenv("DCC_MCP_ZBRUSH_BOOTSTRAP_ERRORS", str(error_log))
    monkeypatch.setattr(bridge, "_running_in_zbrush", lambda: True)
    monkeypatch.setattr(bridge, "_install_menu", lambda: True)
    monkeypatch.setattr(bridge, "_start_bridge", MagicMock(side_effect=RuntimeError("socket bind failed")))

    try:
        bridge.bootstrap_bridge()
    except RuntimeError:
        pass

    payload = json.loads(error_log.read_text(encoding="utf-8").splitlines()[-1])
    assert payload["stage"] == "sidecar_bootstrap"
    assert payload["reason"] == "socket bind failed"
    assert payload["exception_type"] == "RuntimeError"


def test_bridge_registers_official_palette_and_buttons() -> None:
    bridge = _load_bridge_plugin()
    zbc = MagicMock()
    zbc.exists.return_value = False
    zbc.add_palette.return_value = True
    zbc.add_button.return_value = True

    assert bridge._install_menu(zbc) is True
    zbc.add_palette.assert_called_once_with("DCC Buddy", docking_bar=1)
    assert [args.args[0] for args in zbc.add_button.call_args_list] == [
        "DCC Buddy:Copy Instance ID",
        "DCC Buddy:Server Info",
        "DCC Buddy:About DCC Buddy",
    ]


def test_bridge_menu_callbacks_accept_sender_and_dispatch_actions() -> None:
    bridge = _load_bridge_plugin()
    zbc = MagicMock()
    zbc.exists.return_value = False
    zbc.add_palette.return_value = True
    zbc.add_button.return_value = True
    bridge.dcc_mcp_copy_instance_id = MagicMock()
    bridge.dcc_mcp_show_server_info = MagicMock()
    bridge.dcc_mcp_show_about = MagicMock()

    assert bridge._install_menu(zbc) is True
    callbacks = [args.args[2] for args in zbc.add_button.call_args_list]
    for callback in callbacks:
        callback("DCC Buddy:test")

    bridge.dcc_mcp_copy_instance_id.assert_called_once_with()
    bridge.dcc_mcp_show_server_info.assert_called_once_with()
    bridge.dcc_mcp_show_about.assert_called_once_with()


def test_bridge_qt_fallback_imports_pyside6_qtwidgets(monkeypatch) -> None:
    bridge = _load_bridge_plugin()
    qt6_widgets = MagicMock()
    imported: list[str] = []

    def import_module(name: str):
        imported.append(name)
        if name == "PySide2.QtWidgets":
            raise ImportError(name)
        return qt6_widgets

    monkeypatch.setattr(bridge, "_import_zbc", MagicMock(side_effect=ImportError))
    monkeypatch.setattr(bridge.importlib, "import_module", import_module)

    bridge._show_message("Title", "Body")

    assert imported == ["PySide2.QtWidgets", "PySide6.QtWidgets"]
    qt6_widgets.QMessageBox.information.assert_called_once_with(None, "Title", "Body")


def test_standalone_plugin_instance_id_fails_closed(monkeypatch) -> None:
    bridge = _load_bridge_plugin()
    show_message = MagicMock()
    monkeypatch.setattr(bridge, "_show_message", show_message)
    monkeypatch.setenv("DCC_MCP_INSTANCE_ID", "must-not-be-used")

    bridge._fallback_copy_instance_id()

    assert "dcc-mcp-cli list" in show_message.call_args.args[1]


def test_bridge_dispatches_refine_active_subtool_on_host_thread() -> None:
    bridge = _load_bridge_plugin()
    mock_zbc = MagicMock()
    mock_zbc.get_active_tool_path.return_value = r"F:\models\signal_forge"
    mock_zbc.query_mesh3d.return_value = [1_000.0]
    mock_zbc.get.side_effect = lambda path: {"Tool:Deformation:Polish": 3.0, "Tool:Deformation:Inflate": -2.0}[path]
    bridge._import_zbc = lambda: mock_zbc

    response = bridge._handle_zbrush_request(
        "refine_active_subtool",
        {"subdivision_levels": 2, "polish": 8, "inflate": 0.5},
        42,
    )

    assert response["result"]["subdivision_levels"] == 2
    assert response["result"]["subtool_name"] == "signal_forge"
    assert mock_zbc.press.call_args_list == [
        call("Tool:Geometry:Divide"),
        call("Tool:Geometry:Divide"),
    ]
    assert mock_zbc.set.call_args_list == [
        call("Tool:Deformation:Polish", 8.0),
        call("Tool:Deformation:Inflate", 0.5),
        call("Tool:Deformation:Polish", 3.0),
        call("Tool:Deformation:Inflate", -2.0),
    ]


def test_bridge_dispatches_remesh_active_subtool_quietly() -> None:
    bridge = _load_bridge_plugin()
    mock_zbc = MagicMock()
    mock_zbc.exists.return_value = True
    mock_zbc.query_mesh3d.side_effect = ([5_000_000.0], [48_672.0])
    mock_zbc.get_active_tool_path.return_value = r"F:\models\fantasy-dragon-remeshed"
    bridge._import_zbc = lambda: mock_zbc

    response = bridge._handle_zbrush_request(
        "remesh_active_subtool",
        {"target_face_count": 50_000, "duplicate": True},
        43,
    )

    assert response["result"]["face_count_before"] == 5_000_000
    assert response["result"]["face_count_after"] == 48_672
    assert response["result"]["target_face_count"] == 50_000
    assert mock_zbc.press.call_args_list == [
        call("Tool:SubTool:Duplicate"),
        call("Tool:Geometry:ZRemesher"),
    ]
    mock_zbc.set.assert_called_once_with("Tool:Geometry:ZRemesher:Target Polygons Count", 50.0)
    assert mock_zbc.show_actions.call_args_list == [call(0), call(1)]


def test_bridge_inspects_active_mesh_counts_uvs_and_bounds() -> None:
    bridge = _load_bridge_plugin()
    mock_zbc = MagicMock()
    mock_zbc.query_mesh3d.side_effect = lambda property_id: {
        0: [2_499_970.0],
        1: [5_000_000.0],
        2: [-0.8, -1.0, -0.6, 0.8, 1.0, 0.6],
        3: [0.0, 0.0, 1.0, 1.0],
        8: [37.79],
    }[property_id]
    mock_zbc.is_polymesh3d_solid.return_value = False
    mock_zbc.get_active_tool_path.return_value = r"F:\models\fantasy-dragon"
    bridge._import_zbc = lambda: mock_zbc

    result = bridge._inspect_active_mesh()

    assert result == {
        "active_tool_path": r"F:\models\fantasy-dragon",
        "subtool_name": "fantasy-dragon",
        "point_count": 2_499_970,
        "face_count": 5_000_000,
        "bounds": [-0.8, -1.0, -0.6, 0.8, 1.0, 0.6],
        "uv_bounds": [0.0, 0.0, 1.0, 1.0],
        "has_uvs": True,
        "mesh_area": 37.79,
        "solid": False,
    }


def test_bridge_rejects_map_bake_without_uvs(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    output_path = tmp_path / "normal.tif"
    mock_zbc = MagicMock()
    mock_zbc.query_mesh3d.return_value = [0.0, 0.0, 0.0, 0.0]
    bridge._import_zbc = lambda: mock_zbc

    result = bridge._bake_active_subtool_map("normal", str(output_path), 1024, 1024, True, 8)

    assert result["error"] == "UVS_MISSING"
    assert result["output_path"] == str(output_path)
    mock_zbc.create_normal_map.assert_not_called()
    mock_zbc.set_next_filename.assert_not_called()


def test_bridge_bakes_normal_map_quietly_and_atomically(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    output_path = tmp_path / "normal.tif"
    mock_zbc = MagicMock()
    mock_zbc.exists.return_value = True
    mock_zbc.query_mesh3d.return_value = [0.0, 0.0, 1.0, 1.0]
    mock_zbc.get.side_effect = lambda path: {
        "Tool:UV Map:UV Map Size": 2048.0,
        "Tool:UV Map:UV Map Border": 4.0,
        "Tool:Normal Map:SmoothUV": 0.0,
        "Tool:Normal Map:Tangent": 0.0,
    }[path]
    lower_res_enabled = iter((True, True, False))
    mock_zbc.is_enabled.side_effect = lambda path: (
        next(lower_res_enabled) if path == "Tool:Geometry:Lower Res" else True
    )
    state: dict[str, str] = {}
    mock_zbc.set_next_filename.side_effect = lambda path: state.update(path=path)

    def press(item_path: str) -> None:
        if item_path == "Texture:Export":
            Path(state["path"]).write_bytes(b"normal-map")

    mock_zbc.press.side_effect = press
    bridge._import_zbc = lambda: mock_zbc

    result = bridge._bake_active_subtool_map("normal", str(output_path), 1024, 1024, True, 8)

    assert result["output_path"] == str(output_path)
    assert result["map_type"] == "normal"
    assert result["bytes"] == len(b"normal-map")
    assert output_path.read_bytes() == b"normal-map"
    mock_zbc.create_normal_map.assert_not_called()
    assert mock_zbc.press.call_args_list == [
        call("Tool:Geometry:Lower Res"),
        call("Tool:Geometry:Lower Res"),
        call("Tool:Normal Map:Create NormalMap"),
        call("Tool:Normal Map:Clone NM"),
        call("Texture:Export"),
        call("Tool:Geometry:Higher Res"),
        call("Tool:Geometry:Higher Res"),
    ]
    assert mock_zbc.set.call_args_list == [
        call("Tool:UV Map:UV Map Size", 1024),
        call("Tool:UV Map:UV Map Border", 8),
        call("Tool:Normal Map:SmoothUV", 1),
        call("Tool:Normal Map:Tangent", 1),
        call("Tool:UV Map:UV Map Size", 2048.0),
        call("Tool:UV Map:UV Map Border", 4.0),
        call("Tool:Normal Map:SmoothUV", 0.0),
        call("Tool:Normal Map:Tangent", 0.0),
    ]
    assert mock_zbc.show_actions.call_args_list == [call(0), call(1)]


def test_bridge_bakes_displacement_map_through_alpha_palette(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    output_path = tmp_path / "displacement.tif"
    mock_zbc = MagicMock()
    mock_zbc.exists.return_value = True
    mock_zbc.is_enabled.side_effect = lambda path: path != "Tool:Geometry:Lower Res"
    mock_zbc.query_mesh3d.return_value = [0.0, 0.0, 1.0, 1.0]
    mock_zbc.get.side_effect = lambda path: {
        "Tool:UV Map:UV Map Size": 2048.0,
        "Tool:UV Map:UV Map Border": 4.0,
        "Tool:Displacement Map:SmoothUV": 1.0,
    }[path]
    state: dict[str, str] = {}
    mock_zbc.set_next_filename.side_effect = lambda path: state.update(path=path)

    def press(item_path: str) -> None:
        if item_path == "Alpha:Export":
            Path(state["path"]).write_bytes(b"displacement-map")

    mock_zbc.press.side_effect = press
    bridge._import_zbc = lambda: mock_zbc

    result = bridge._bake_active_subtool_map("displacement", str(output_path), 512, 512, False, 2)

    assert result["bytes"] == len(b"displacement-map")
    assert output_path.read_bytes() == b"displacement-map"
    mock_zbc.create_displacement_map.assert_not_called()
    assert mock_zbc.press.call_args_list == [
        call("Tool:Displacement Map:Create DispMap"),
        call("Tool:Displacement Map:Clone Disp"),
        call("Alpha:Export"),
    ]
    assert mock_zbc.set.call_args_list == [
        call("Tool:UV Map:UV Map Size", 512),
        call("Tool:UV Map:UV Map Border", 2),
        call("Tool:Displacement Map:SmoothUV", 0),
        call("Tool:UV Map:UV Map Size", 2048.0),
        call("Tool:UV Map:UV Map Border", 4.0),
        call("Tool:Displacement Map:SmoothUV", 1.0),
    ]


def test_bridge_rejects_non_square_map_size(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    bridge._import_zbc = MagicMock()

    result = bridge._bake_active_subtool_map("normal", str(tmp_path / "normal.tif"), 1024, 512, True, 8)

    assert result["error"] == "NON_SQUARE_MAP"
    bridge._import_zbc.assert_not_called()


def test_bridge_reports_when_zbrush_does_not_create_a_map(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    output_path = tmp_path / "normal.tif"
    mock_zbc = MagicMock()
    mock_zbc.exists.return_value = True
    mock_zbc.is_enabled.side_effect = lambda path: (
        path
        not in {
            "Tool:Geometry:Lower Res",
            "Tool:Normal Map:Clone NM",
        }
    )
    mock_zbc.query_mesh3d.return_value = [0.0, 0.0, 1.0, 1.0]
    bridge._import_zbc = lambda: mock_zbc

    result = bridge._bake_active_subtool_map("normal", str(output_path), 512, 512, True, 8)

    assert result["error"] == "MAP_NOT_CREATED"
    assert not output_path.exists()
    mock_zbc.set_next_filename.assert_not_called()


def test_bridge_creates_wrinkle_brush_on_host_thread(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    output = tmp_path / "WrinkleCrease.ZBP"
    mock_zbc = MagicMock()
    mock_zbc.exists.return_value = True
    mock_zbc.get.side_effect = lambda path: bridge._WRINKLE_SETTINGS[path]
    state: dict[str, str] = {}
    mock_zbc.set_next_filename.side_effect = lambda path: state.update(path=path)

    def press(item_path: str) -> None:
        if item_path == "Brush:Save As":
            Path(state["path"]).write_bytes(b"zbp")

    mock_zbc.press.side_effect = press
    bridge._import_zbc = lambda: mock_zbc

    response = bridge._handle_zbrush_request("create_wrinkle_brush", {"output_path": str(output)}, 43)

    assert response["result"]["bytes"] == 3
    assert output.read_bytes() == b"zbp"
    assert mock_zbc.show_actions.call_args_list == [call(0), call(1)]


def test_bridge_restores_existing_brush_when_save_fails(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    output = tmp_path / "WrinkleCrease.ZBP"
    output.write_bytes(b"original")
    mock_zbc = MagicMock()
    mock_zbc.exists.return_value = True
    bridge._import_zbc = lambda: mock_zbc

    response = bridge._handle_zbrush_request("create_wrinkle_brush", {"output_path": str(output)}, 44)

    assert response["error"]["code"] == -32000
    assert output.read_bytes() == b"original"


def test_bridge_rejects_empty_brush_path_before_resolving_it() -> None:
    bridge = _load_bridge_plugin()

    response = bridge._handle_zbrush_request("create_wrinkle_brush", {"output_path": ""}, 45)

    assert response["result"]["error"] == "BRUSH_PATH_MISSING"


def test_bridge_rejects_fbx_before_importing_zbrush_commands(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    asset_file = tmp_path / "asset.fbx"
    asset_file.write_bytes(b"fbx")
    bridge._import_zbc = MagicMock()

    result = bridge._import_to_scene(str(asset_file))

    assert result["error"] == "UNSUPPORTED_FORMAT"
    bridge._import_zbc.assert_not_called()


def test_bridge_duplicates_active_subtool_before_obj_import(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    asset_file = tmp_path / "asset.obj"
    asset_file.write_bytes(b"obj")
    mock_zbc = MagicMock()
    mock_zbc.exists.return_value = True
    lower_res_enabled = iter((True, True, False))
    mock_zbc.is_enabled.side_effect = lambda path: (
        next(lower_res_enabled) if path == "Tool:Geometry:Lower Res" else True
    )
    mock_zbc.get_subtool_count.side_effect = [1, 2, 2]
    mock_zbc.get_active_tool_path.return_value = r"F:\models\asset"
    mock_zbc.get_active_subtool_index.return_value = 1
    bridge._import_zbc = lambda: mock_zbc

    result = bridge._import_to_scene(str(asset_file))

    assert result["success"] is True
    assert result["imported_nodes"] == ["asset"]
    assert result["imported_subtool"] == {"index": 1, "name": "asset"}
    assert (result["subtool_count_before"], result["subtool_count_after"]) == (1, 2)
    assert mock_zbc.press.call_args_list == [
        call("Tool:SubTool:Duplicate"),
        call("Tool:Geometry:Lower Res"),
        call("Tool:Geometry:Lower Res"),
        call("Tool:Geometry:Del Higher"),
        call("Tool:Import"),
    ]
    mock_zbc.freeze.assert_not_called()
    assert mock_zbc.show_actions.call_args_list == [call(0), call(1)]


def test_bridge_imports_quad_obj(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    asset_file = tmp_path / "quad.obj"
    asset_file.write_text(
        "v 0 0 0\nv 1 0 0\nv 1 1 0\nv 0 1 0\nf 1 2 3 4\n",
        encoding="utf-8",
    )
    mock_zbc = MagicMock()
    mock_zbc.exists.return_value = False
    mock_zbc.query_mesh3d.return_value = [0]
    mock_zbc.get_subtool_count.side_effect = [1, 1]
    mock_zbc.get_active_tool_path.return_value = "/ZBrush/quad"
    bridge._import_zbc = lambda: mock_zbc

    result = bridge._import_to_scene(str(asset_file))

    assert result["success"] is True
    mock_zbc.press.assert_called_once_with("Tool:Import")


def test_bridge_imports_into_empty_tool_without_duplicate(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    asset_file = tmp_path / "asset.obj"
    asset_file.write_bytes(b"obj")
    mock_zbc = MagicMock()
    mock_zbc.exists.return_value = False
    mock_zbc.query_mesh3d.return_value = [0]
    mock_zbc.get_subtool_count.side_effect = [1, 1]
    mock_zbc.get_active_tool_path.return_value = "/ZBrush/asset"
    bridge._import_zbc = lambda: mock_zbc

    result = bridge._import_to_scene(str(asset_file))

    assert result["success"] is True
    mock_zbc.press.assert_called_once_with("Tool:Import")
    mock_zbc.is_enabled.assert_not_called()


def test_bridge_aborts_import_when_duplicate_fails(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    asset_file = tmp_path / "asset.obj"
    asset_file.write_bytes(b"obj")
    mock_zbc = MagicMock()
    mock_zbc.exists.return_value = True
    mock_zbc.is_enabled.return_value = True
    mock_zbc.get_subtool_count.side_effect = [1, 1]
    bridge._import_zbc = lambda: mock_zbc

    result = bridge._import_to_scene(str(asset_file))

    assert result["error"] == "SUBTOOL_CREATE_FAILED"
    mock_zbc.set_next_filename.assert_not_called()
    mock_zbc.press.assert_called_once_with("Tool:SubTool:Duplicate")
    assert mock_zbc.show_actions.call_args_list == [call(0), call(1)]


def _export_zbc(content: bytes = b"o asset\n") -> MagicMock:
    mock_zbc = MagicMock()
    mock_zbc.get_active_tool_path.return_value = r"F:\models\asset"
    state: dict[str, str] = {}
    mock_zbc.set_next_filename.side_effect = lambda path: state.update(path=path)

    def press(item_path: str) -> None:
        if item_path == "Tool:Export" and content:
            Path(state["path"]).write_bytes(content)

    mock_zbc.press.side_effect = press
    return mock_zbc


def test_bridge_exports_without_drawing_ui_actions(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    output_path = tmp_path / "asset.obj"
    mock_zbc = _export_zbc()
    bridge._import_zbc = lambda: mock_zbc

    result = bridge._export_active_subtool_obj(str(output_path))

    assert result["subtool_name"] == "asset"
    assert result["output_path"] == str(output_path)
    assert result["bytes"] == len(b"o asset\n")
    assert output_path.read_bytes() == b"o asset\n"
    assert [item.name for item in tmp_path.iterdir()] == ["asset.obj"]
    mock_zbc.press.assert_called_once_with("Tool:Export")
    mock_zbc.freeze.assert_not_called()
    assert mock_zbc.show_actions.call_args_list == [call(0), call(1)]


@pytest.mark.parametrize(
    "output_path, error",
    [
        ("", "OUTPUT_PATH_NOT_ABSOLUTE"),
        ("asset.obj", "OUTPUT_PATH_NOT_ABSOLUTE"),
        ("relative/dir/asset.obj", "OUTPUT_PATH_NOT_ABSOLUTE"),
    ],
)
def test_bridge_export_requires_an_absolute_path(output_path, error) -> None:
    bridge = _load_bridge_plugin()
    bridge._import_zbc = MagicMock()

    result = bridge._export_active_subtool_obj(output_path)

    assert result["error"] == error
    bridge._import_zbc.assert_not_called()


def test_bridge_export_requires_an_obj_extension(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    bridge._import_zbc = MagicMock()

    for name in ("asset.fbx", "asset", "asset.obj.txt"):
        result = bridge._export_active_subtool_obj(str(tmp_path / name))
        assert result["error"] == "UNSUPPORTED_FORMAT"

    bridge._import_zbc.assert_not_called()


def test_bridge_export_requires_an_existing_directory(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    bridge._import_zbc = MagicMock()

    result = bridge._export_active_subtool_obj(str(tmp_path / "missing" / "asset.obj"))

    assert result["error"] == "OUTPUT_DIR_MISSING"
    bridge._import_zbc.assert_not_called()


def test_bridge_export_refuses_to_replace_an_existing_file_by_default(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    output_path = tmp_path / "asset.obj"
    output_path.write_bytes(b"original")
    mock_zbc = _export_zbc()
    bridge._import_zbc = lambda: mock_zbc

    result = bridge._export_active_subtool_obj(str(output_path))

    assert result["error"] == "OUTPUT_EXISTS"
    assert output_path.read_bytes() == b"original"
    mock_zbc.press.assert_not_called()


def test_bridge_export_replaces_an_existing_file_when_overwrite_is_true(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    output_path = tmp_path / "asset.obj"
    output_path.write_bytes(b"original")
    bridge._import_zbc = lambda: _export_zbc(b"new mesh")

    result = bridge._export_active_subtool_obj(str(output_path), True)

    assert result["bytes"] == len(b"new mesh")
    assert output_path.read_bytes() == b"new mesh"
    assert [item.name for item in tmp_path.iterdir()] == ["asset.obj"]


def test_bridge_export_reports_a_missing_export_and_keeps_the_existing_file(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    output_path = tmp_path / "asset.obj"
    output_path.write_bytes(b"original")
    mock_zbc = MagicMock()
    bridge._import_zbc = lambda: mock_zbc

    result = bridge._export_active_subtool_obj(str(output_path), True)

    assert result["error"] == "EXPORT_FAILED"
    assert output_path.read_bytes() == b"original"
    assert [item.name for item in tmp_path.iterdir()] == ["asset.obj"]


def test_bridge_export_reports_an_empty_export_and_removes_it(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    output_path = tmp_path / "asset.obj"
    mock_zbc = MagicMock()
    state: dict[str, str] = {}
    mock_zbc.set_next_filename.side_effect = lambda path: state.update(path=path)
    mock_zbc.press.side_effect = lambda _item_path: Path(state["path"]).write_bytes(b"")
    bridge._import_zbc = lambda: mock_zbc

    result = bridge._export_active_subtool_obj(str(output_path))

    assert result["error"] == "EXPORT_FAILED"
    assert list(tmp_path.iterdir()) == []


def test_bridge_export_does_not_replace_a_file_that_appears_during_the_export(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    output_path = tmp_path / "asset.obj"
    mock_zbc = _export_zbc()
    export = mock_zbc.press.side_effect

    def press(item_path: str) -> None:
        export(item_path)
        output_path.write_bytes(b"raced")

    mock_zbc.press.side_effect = press
    bridge._import_zbc = lambda: mock_zbc

    result = bridge._export_active_subtool_obj(str(output_path))

    assert result["error"] == "OUTPUT_EXISTS"
    assert output_path.read_bytes() == b"raced"
    assert [item.name for item in tmp_path.iterdir()] == ["asset.obj"]


def test_bridge_export_cleans_up_the_staging_file_when_zbrush_fails(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    mock_zbc = _export_zbc()
    export = mock_zbc.press.side_effect

    def press(item_path: str) -> None:
        export(item_path)
        raise RuntimeError("export crashed")

    mock_zbc.press.side_effect = press
    bridge._import_zbc = lambda: mock_zbc

    with pytest.raises(RuntimeError, match="export crashed"):
        bridge._export_active_subtool_obj(str(tmp_path / "asset.obj"))

    assert list(tmp_path.iterdir()) == []


def test_bridge_export_dispatch_passes_overwrite_through(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    output_path = tmp_path / "asset.obj"
    output_path.write_bytes(b"original")
    bridge._import_zbc = lambda: _export_zbc(b"new")

    refused = bridge._handle_zbrush_request("export_active_subtool_obj", {"output_path": str(output_path)}, 1)
    replaced = bridge._handle_zbrush_request(
        "export_active_subtool_obj", {"output_path": str(output_path), "overwrite": True}, 2
    )

    assert refused["result"]["error"] == "OUTPUT_EXISTS"
    assert replaced["result"]["bytes"] == 3


def test_bridge_captures_turntable_and_restores_transform(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    mock_zbc = MagicMock()
    mock_zbc.exists.return_value = True
    mock_zbc.get.side_effect = lambda item_path: 0 if item_path == "Transform:PolyF" else 1
    base_transform = [480.0, 360.0, 0.0, 300.0, 300.0, 300.0, 5.0, 10.0, 175.0]
    mock_zbc.get_transform.return_value = base_transform
    state: dict[str, str] = {}
    mock_zbc.set_next_filename.side_effect = lambda path: state.update(path=path)

    def press(item_path: str) -> None:
        if item_path == "Document:Export":
            Path(state["path"]).write_bytes(b"psd")

    mock_zbc.press.side_effect = press
    bridge._import_zbc = lambda: mock_zbc

    response = bridge._handle_zbrush_request(
        "capture_turntable",
        {
            "output_dir": str(tmp_path),
            "angles": [0, 90],
            "prefix": "dragon",
            "bpr_render": True,
            "polyframe": True,
        },
        46,
    )

    assert [frame["angle"] for frame in response["result"]["frames"]] == [0.0, 90.0]
    assert (tmp_path / "dragon-000.psd").read_bytes() == b"psd"
    assert (tmp_path / "dragon-001.psd").read_bytes() == b"psd"
    assert mock_zbc.set_transform.call_args_list[-1] == call(*base_transform)
    polyframe_sets = [item for item in mock_zbc.set.call_args_list if item.args[0] == "Transform:PolyF"]
    assert polyframe_sets == [call("Transform:PolyF", 1), call("Transform:PolyF", 0)]
    mock_zbc.press_key.assert_not_called()
    assert mock_zbc.show_actions.call_args_list == [call(0), call(1)]


def test_bridge_rejects_turntable_capture_outside_edit_mode(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    mock_zbc = MagicMock()
    mock_zbc.exists.return_value = True
    mock_zbc.get.return_value = 0
    bridge._import_zbc = lambda: mock_zbc

    result = bridge._capture_turntable(str(tmp_path), [0], "dragon", False, False)

    assert result["error"] == "EDIT_MODE_REQUIRED"
    mock_zbc.get_transform.assert_not_called()
    mock_zbc.set_next_filename.assert_not_called()


def test_bridge_restores_polyframe_that_was_already_on(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    mock_zbc = MagicMock()
    mock_zbc.exists.return_value = True
    mock_zbc.get.return_value = 1
    mock_zbc.get_transform.return_value = [0.0] * 9
    bridge._import_zbc = lambda: mock_zbc

    response = bridge._handle_zbrush_request(
        "capture_turntable",
        {"output_dir": str(tmp_path), "angles": [0], "prefix": "dragon", "bpr_render": False, "polyframe": True},
        47,
    )

    assert response["error"]["code"] == -32000
    polyframe_sets = [item for item in mock_zbc.set.call_args_list if item.args[0] == "Transform:PolyF"]
    assert polyframe_sets == [call("Transform:PolyF", 1), call("Transform:PolyF", 1)]
    mock_zbc.press_key.assert_not_called()


def test_bridge_refuses_polyframe_capture_without_the_control(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    mock_zbc = MagicMock()
    mock_zbc.exists.side_effect = lambda item_path: item_path != "Transform:PolyF"
    bridge._import_zbc = lambda: mock_zbc

    response = bridge._handle_zbrush_request(
        "capture_turntable",
        {"output_dir": str(tmp_path), "angles": [0], "prefix": "dragon", "bpr_render": False, "polyframe": True},
        48,
    )

    assert "Transform:PolyF" in response["error"]["message"]
    mock_zbc.press_key.assert_not_called()


def test_plugin_honours_a_larger_request_budget_within_the_cap() -> None:
    bridge = _load_bridge_plugin()
    assert bridge._requested_timeout({}) == bridge._REQUEST_TIMEOUT_SECONDS
    assert bridge._requested_timeout({"timeout_sec": 1080}) == 1080.0
    assert bridge._requested_timeout({"timeout_sec": 10**6}) == bridge._MAX_REQUEST_TIMEOUT_SECONDS
    for invalid in (True, "soon", -1, 0, float("nan"), float("inf")):
        assert bridge._requested_timeout({"timeout_sec": invalid}) == bridge._REQUEST_TIMEOUT_SECONDS


@pytest.mark.parametrize("duplicate_exists, duplicate_enabled", [(False, False), (True, False)])
def test_bridge_refuses_to_import_over_a_mesh_when_duplicate_is_unavailable(
    tmp_path, duplicate_exists, duplicate_enabled
) -> None:
    bridge = _load_bridge_plugin()
    asset_file = tmp_path / "asset.obj"
    asset_file.write_bytes(b"obj")
    mock_zbc = MagicMock()
    mock_zbc.exists.return_value = duplicate_exists
    mock_zbc.is_enabled.return_value = duplicate_enabled
    mock_zbc.query_mesh3d.return_value = [1200]
    bridge._import_zbc = lambda: mock_zbc

    result = bridge._import_to_scene(str(asset_file))

    assert result["success"] is False
    assert result["error"] == "SUBTOOL_DUPLICATE_UNAVAILABLE"
    mock_zbc.press.assert_not_called()
    mock_zbc.set_next_filename.assert_not_called()


def test_bridge_refuses_to_import_when_the_mesh_cannot_be_inspected(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    asset_file = tmp_path / "asset.obj"
    asset_file.write_bytes(b"obj")
    mock_zbc = MagicMock()
    mock_zbc.exists.return_value = False
    mock_zbc.query_mesh3d.side_effect = RuntimeError("no mesh in edit mode")
    bridge._import_zbc = lambda: mock_zbc

    result = bridge._import_to_scene(str(asset_file))

    assert result["error"] == "SUBTOOL_DUPLICATE_UNAVAILABLE"
    mock_zbc.press.assert_not_called()


def _failing_import_zbc(delete_enabled: bool = True) -> MagicMock:
    mock_zbc = MagicMock()
    mock_zbc.exists.return_value = True
    mock_zbc.is_enabled.side_effect = lambda path: (
        path == "Tool:SubTool:Duplicate" or (delete_enabled and path == "Tool:SubTool:Delete")
    )
    counts = {"subtools": 1}

    def press(path: str) -> None:
        if path == "Tool:SubTool:Duplicate":
            counts["subtools"] += 1
        elif path == "Tool:SubTool:Delete":
            counts["subtools"] -= 1
        elif path == "Tool:Import":
            raise RuntimeError("importer failed")

    mock_zbc.press.side_effect = press
    mock_zbc.get_subtool_count.side_effect = lambda: counts["subtools"]
    return mock_zbc


def test_bridge_deletes_the_duplicate_when_import_fails(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    asset_file = tmp_path / "asset.obj"
    asset_file.write_bytes(b"obj")
    mock_zbc = _failing_import_zbc()
    bridge._import_zbc = lambda: mock_zbc

    result = bridge._import_to_scene(str(asset_file))

    assert result["success"] is False
    assert result["error"] == "IMPORT_FAILED"
    assert "importer failed" in result["message"]
    assert result["duplicate_removed"] is True
    assert mock_zbc.press.call_args_list[-1] == call("Tool:SubTool:Delete")
    assert mock_zbc.show_actions.call_args_list == [call(0), call(1)]


def test_bridge_reports_a_duplicate_it_could_not_delete(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    asset_file = tmp_path / "asset.obj"
    asset_file.write_bytes(b"obj")
    bridge._import_zbc = lambda: _failing_import_zbc(delete_enabled=False)

    result = bridge._import_to_scene(str(asset_file))

    assert result["error"] == "IMPORT_FAILED"
    assert result["duplicate_removed"] is False


def test_listener_uses_exclusive_address_use_on_windows(monkeypatch) -> None:
    import socket

    bridge = _load_bridge_plugin()
    monkeypatch.setattr(bridge.sys, "platform", "win32")
    assert bridge._listener_socket_option() == bridge._SO_EXCLUSIVEADDRUSE
    assert bridge._listener_socket_option() != socket.SO_REUSEADDR
    monkeypatch.setattr(bridge.sys, "platform", "linux")
    assert bridge._listener_socket_option() == socket.SO_REUSEADDR
    monkeypatch.setattr(bridge.sys, "platform", "darwin")
    assert bridge._listener_socket_option() == socket.SO_REUSEADDR


def test_listener_applies_the_selected_option_before_binding(monkeypatch) -> None:
    import socket

    bridge = _load_bridge_plugin()
    monkeypatch.setattr(bridge.sys, "platform", "win32")
    events: list[tuple] = []
    fake = MagicMock()
    fake.__enter__.return_value = fake
    fake.setsockopt.side_effect = lambda *args: events.append(("setsockopt", *args))

    def bind(address) -> None:
        events.append(("bind", address))
        raise OSError("in use")

    fake.bind.side_effect = bind
    monkeypatch.setattr(bridge.socket, "socket", lambda *_args: fake)
    monkeypatch.setattr(bridge, "_report_listener_failure", MagicMock())

    with pytest.raises(OSError, match="in use"):
        bridge._serve_forever("127.0.0.1", 9876)

    assert events[0] == ("setsockopt", socket.SOL_SOCKET, bridge._SO_EXCLUSIVEADDRUSE, 1)
    assert events[1] == ("bind", ("127.0.0.1", 9876))


def test_bind_failure_is_reported_without_a_bridge_log(monkeypatch) -> None:
    import contextlib
    import io

    bridge = _load_bridge_plugin()
    monkeypatch.delenv("DCC_MCP_ZBRUSH_BRIDGE_LOG", raising=False)
    captured = MagicMock()
    monkeypatch.setattr(bridge, "_capture_bootstrap_error", captured)
    fake = MagicMock()
    fake.__enter__.return_value = fake
    fake.bind.side_effect = OSError("address already in use")
    monkeypatch.setattr(bridge.socket, "socket", lambda *_args: fake)
    console = io.StringIO()

    with contextlib.redirect_stdout(console), pytest.raises(OSError, match="already in use"):
        bridge._serve_forever("127.0.0.1", 9876)

    assert "could not listen on 127.0.0.1:9876" in console.getvalue()
    assert "address already in use" in console.getvalue()
    stage, error = captured.call_args.args
    assert stage == "socket_bind"
    assert isinstance(error, OSError)


def _talk_to_plugin(plugin, send: bytes, *, hold_open: bool = False) -> bytes:
    """Run ``plugin._serve_client`` against a real socket and return what it wrote back."""
    import socket

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(2)
        with socket.create_connection(listener.getsockname(), timeout=2) as client:
            conn, _ = listener.accept()
            sender = threading.Thread(target=lambda: _send_quietly(client, send), daemon=True)
            sender.start()
            plugin._serve_client(conn)
            sender.join(timeout=2)
            if not hold_open:
                client.shutdown(socket.SHUT_WR)
            client.settimeout(2)
            data = b""
            try:
                while True:
                    part = client.recv(65536)
                    if not part:
                        break
                    data += part
            except OSError:
                pass
    return data


def _send_quietly(client, data: bytes) -> None:
    try:
        client.sendall(data)
    except OSError:
        pass


def test_invalid_json_gets_a_parse_error_instead_of_killing_the_thread() -> None:
    plugin = _load_bridge_plugin()

    reply = json.loads(_talk_to_plugin(plugin, b"{not json\n"))

    assert reply["error"]["code"] == -32700
    assert reply["id"] is None


def test_invalid_utf8_gets_a_parse_error() -> None:
    plugin = _load_bridge_plugin()

    reply = json.loads(_talk_to_plugin(plugin, b'{"method": "\xff\xfe"}\n'))

    assert reply["error"]["code"] == -32700


def test_non_object_request_is_an_invalid_request() -> None:
    plugin = _load_bridge_plugin()

    for body in (b"[1, 2]\n", b'"ping"\n', b"42\n", b"null\n"):
        assert json.loads(_talk_to_plugin(plugin, body))["error"]["code"] == -32600


def test_incomplete_request_times_out_with_an_error_reply() -> None:
    plugin = _load_bridge_plugin()
    plugin._CLIENT_READ_SECONDS = 0.1

    reply = json.loads(_talk_to_plugin(plugin, b'{"method": "ping"', hold_open=True))

    assert reply["error"]["code"] == -32600
    assert "no complete request line" in reply["error"]["message"]


def test_request_size_cap_is_one_megabyte() -> None:
    assert _load_bridge_plugin()._MAX_REQUEST_BYTES == 1024 * 1024


def test_oversized_request_is_rejected_without_being_parsed() -> None:
    plugin = _load_bridge_plugin()
    plugin._MAX_REQUEST_BYTES = 1000
    plugin._route_request = MagicMock()
    body = b'{"method": "execute_python", "params": {"code": "' + b"x" * 5000 + b'"}}\n'

    reply = json.loads(_talk_to_plugin(plugin, body))

    assert reply["error"]["code"] == -32600
    assert "larger than 1000 bytes" in reply["error"]["message"]
    plugin._route_request.assert_not_called()


def test_request_without_newline_is_capped_while_reading() -> None:
    plugin = _load_bridge_plugin()
    plugin._MAX_REQUEST_BYTES = 1000
    plugin._route_request = MagicMock()

    reply = json.loads(_talk_to_plugin(plugin, b"x" * 200_000, hold_open=True))

    assert reply["error"]["code"] == -32600
    plugin._route_request.assert_not_called()


def test_a_normal_request_still_round_trips() -> None:
    plugin = _load_bridge_plugin()

    reply = json.loads(_talk_to_plugin(plugin, b'{"id": 3, "method": "ping"}\n'))

    assert reply["id"] == 3
    assert reply["result"]["ok"] is True


def test_handler_traceback_is_wrapped_in_a_dict() -> None:
    plugin = _load_bridge_plugin()

    def explode() -> dict:
        raise RuntimeError("boom")

    plugin._get_scene_info = explode

    response = plugin._handle_zbrush_request("get_scene_info", {}, 9)

    assert response["error"]["code"] == -32000
    assert response["error"]["message"] == "boom"
    assert isinstance(response["error"]["data"], dict)
    assert "RuntimeError: boom" in response["error"]["data"]["traceback"]


def test_client_keeps_the_plugin_traceback(monkeypatch) -> None:
    from dcc_mcp_zbrush.bridge import SocketBridge, ZBrushBridgeError

    plugin = _load_bridge_plugin()
    plugin._get_scene_info = MagicMock(side_effect=RuntimeError("boom"))
    reply = plugin._handle_zbrush_request("get_scene_info", {}, 9)
    bridge = SocketBridge()
    monkeypatch.setattr(bridge, "_send", lambda _data, **_kw: json.dumps(reply).encode())

    with pytest.raises(ZBrushBridgeError) as caught:
        bridge.call("get_scene_info")

    assert "RuntimeError: boom" in caught.value.data["traceback"]


def _bake_zbc(content: bytes = b"new-map") -> MagicMock:
    mock_zbc = MagicMock()
    mock_zbc.exists.return_value = True
    mock_zbc.is_enabled.side_effect = lambda path: path != "Tool:Geometry:Lower Res"
    mock_zbc.query_mesh3d.return_value = [0.0, 0.0, 1.0, 1.0]
    mock_zbc.get.return_value = 1.0
    state: dict[str, str] = {}
    mock_zbc.set_next_filename.side_effect = lambda path: state.update(path=path)

    def press(item_path: str) -> None:
        if item_path == "Texture:Export":
            Path(state["path"]).write_bytes(content)

    mock_zbc.press.side_effect = press
    return mock_zbc


def test_bake_refuses_to_replace_an_existing_output_by_default(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    output_path = tmp_path / "normal.tif"
    output_path.write_bytes(b"original")
    mock_zbc = _bake_zbc()
    bridge._import_zbc = lambda: mock_zbc

    result = bridge._bake_active_subtool_map("normal", str(output_path), 512, 512, True, 8)

    assert result["success"] is False
    assert result["error"] == "OUTPUT_EXISTS"
    assert output_path.read_bytes() == b"original"
    mock_zbc.press.assert_not_called()


def test_bake_replaces_an_existing_output_when_overwrite_is_true(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    output_path = tmp_path / "normal.tif"
    output_path.write_bytes(b"original")
    bridge._import_zbc = lambda: _bake_zbc()

    result = bridge._bake_active_subtool_map("normal", str(output_path), 512, 512, True, 8, True)

    assert result["output_path"] == str(output_path)
    assert output_path.read_bytes() == b"new-map"
    assert [item.name for item in tmp_path.iterdir()] == ["normal.tif"]


def test_bake_does_not_replace_a_file_that_appears_during_the_bake(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    output_path = tmp_path / "normal.tif"
    mock_zbc = _bake_zbc()
    export = mock_zbc.press.side_effect

    def press(item_path: str) -> None:
        export(item_path)
        if item_path == "Texture:Export":
            output_path.write_bytes(b"raced")

    mock_zbc.press.side_effect = press
    bridge._import_zbc = lambda: mock_zbc

    result = bridge._bake_active_subtool_map("normal", str(output_path), 512, 512, True, 8)

    assert result["error"] == "OUTPUT_EXISTS"
    assert output_path.read_bytes() == b"raced"
    assert [item.name for item in tmp_path.iterdir()] == ["normal.tif"]


def test_bake_dispatch_passes_overwrite_through(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    output_path = tmp_path / "normal.tif"
    output_path.write_bytes(b"original")
    bridge._import_zbc = lambda: _bake_zbc()
    params = {"map_type": "normal", "output_path": str(output_path), "width": 512, "height": 512}

    refused = bridge._handle_zbrush_request("bake_active_subtool_map", params, 1)
    replaced = bridge._handle_zbrush_request("bake_active_subtool_map", {**params, "overwrite": True}, 2)

    assert refused["result"]["error"] == "OUTPUT_EXISTS"
    assert replaced["result"]["bytes"] == len(b"new-map")


def test_bake_stops_lowering_at_the_cap_and_restores_what_it_lowered(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    output_path = tmp_path / "normal.tif"
    mock_zbc = _bake_zbc()
    mock_zbc.is_enabled.side_effect = lambda path: True
    bridge._import_zbc = lambda: mock_zbc

    response = bridge._handle_zbrush_request(
        "bake_active_subtool_map",
        {"map_type": "normal", "output_path": str(output_path), "width": 512, "height": 512},
        50,
    )

    assert response["error"]["code"] == -32000
    assert "Lower Res did not finish after 16 presses" in response["error"]["message"]
    presses = [item.args[0] for item in mock_zbc.press.call_args_list]
    assert presses.count("Tool:Geometry:Lower Res") == 16
    assert presses.count("Tool:Geometry:Higher Res") == 16
    assert "Tool:Normal Map:Create NormalMap" not in presses
    assert not output_path.exists()


def test_import_stops_lowering_at_the_cap_and_deletes_the_duplicate(tmp_path) -> None:
    bridge = _load_bridge_plugin()
    asset_file = tmp_path / "asset.obj"
    asset_file.write_bytes(b"obj")
    mock_zbc = MagicMock()
    mock_zbc.exists.return_value = True
    mock_zbc.is_enabled.return_value = True
    counts = {"subtools": 1}

    def press(path: str) -> None:
        if path == "Tool:SubTool:Duplicate":
            counts["subtools"] += 1
        elif path == "Tool:SubTool:Delete":
            counts["subtools"] -= 1

    mock_zbc.press.side_effect = press
    mock_zbc.get_subtool_count.side_effect = lambda: counts["subtools"]
    bridge._import_zbc = lambda: mock_zbc

    result = bridge._import_to_scene(str(asset_file))

    assert result["success"] is False
    assert result["error"] == "IMPORT_FAILED"
    assert "Lower Res did not finish after 16 presses" in result["message"]
    presses = [item.args[0] for item in mock_zbc.press.call_args_list]
    assert presses.count("Tool:Geometry:Lower Res") == 16
    assert "Tool:Import" not in presses
    assert result["duplicate_removed"] is True


def _bake_with_unrestorable_subdivision(tmp_path, export_error):
    bridge = _load_bridge_plugin()
    mock_zbc = MagicMock()
    mock_zbc.exists.return_value = True
    lower_res_enabled = iter((True, False))
    mock_zbc.is_enabled.side_effect = lambda path: (
        next(lower_res_enabled) if path == "Tool:Geometry:Lower Res" else path != "Tool:Geometry:Higher Res"
    )
    mock_zbc.query_mesh3d.return_value = [0.0, 0.0, 1.0, 1.0]
    mock_zbc.get.return_value = 7.0
    state: dict[str, str] = {}
    mock_zbc.set_next_filename.side_effect = lambda path: state.update(path=path)

    def press(item_path: str) -> None:
        if item_path == "Texture:Export":
            if export_error:
                raise export_error
            Path(state["path"]).write_bytes(b"map")

    mock_zbc.press.side_effect = press
    bridge._import_zbc = lambda: mock_zbc
    return bridge, mock_zbc


def test_failed_subdivision_restore_does_not_mask_the_bake_error(tmp_path) -> None:
    bridge, mock_zbc = _bake_with_unrestorable_subdivision(tmp_path, RuntimeError("export failed"))

    with pytest.raises(RuntimeError, match="export failed") as caught:
        bridge._bake_active_subtool_map("normal", str(tmp_path / "normal.tif"), 512, 512, True, 8)

    assert "could not restore the original subdivision level" in str(caught.value.__cause__)
    restored = [item for item in mock_zbc.set.call_args_list if item.args[1] == 7.0]
    assert len(restored) == 4


def test_failed_subdivision_restore_is_raised_when_the_bake_succeeded(tmp_path) -> None:
    bridge, mock_zbc = _bake_with_unrestorable_subdivision(tmp_path, None)

    with pytest.raises(RuntimeError, match="could not restore the original subdivision level"):
        bridge._bake_active_subtool_map("normal", str(tmp_path / "normal.tif"), 512, 512, True, 8)

    assert not (tmp_path / "normal.tif").exists()


def _plugin_refine_zbc(face_count: float) -> MagicMock:
    mock_zbc = MagicMock()
    mock_zbc.query_mesh3d.return_value = [face_count]
    mock_zbc.get.side_effect = lambda path: {"Tool:Deformation:Polish": 3.0, "Tool:Deformation:Inflate": -2.0}[path]
    return mock_zbc


def test_bridge_refuses_a_refine_over_the_face_ceiling(monkeypatch) -> None:
    bridge = _load_bridge_plugin()
    monkeypatch.delenv("DCC_MCP_ZBRUSH_REFINE_MAX_FACES", raising=False)
    mock_zbc = _plugin_refine_zbc(6_000_000)
    bridge._import_zbc = lambda: mock_zbc

    result = bridge._refine_active_subtool(1, 5, 0)

    assert result["error"] == "REFINE_TOO_LARGE"
    assert (result["face_count"], result["projected_face_count"], result["max_face_count"]) == (
        6_000_000,
        24_000_000,
        20_000_000,
    )
    mock_zbc.press.assert_not_called()
    mock_zbc.set.assert_not_called()


def test_bridge_refine_allows_exactly_the_ceiling_and_honours_the_environment(monkeypatch) -> None:
    bridge = _load_bridge_plugin()
    monkeypatch.delenv("DCC_MCP_ZBRUSH_REFINE_MAX_FACES", raising=False)
    mock_zbc = _plugin_refine_zbc(5_000_000)
    bridge._import_zbc = lambda: mock_zbc

    assert bridge._refine_active_subtool(1, 0, 0)["projected_face_count"] == 20_000_000

    monkeypatch.setenv("DCC_MCP_ZBRUSH_REFINE_MAX_FACES", "1000")
    assert bridge._refine_active_subtool(2, 0, 0)["error"] == "REFINE_TOO_LARGE"
    monkeypatch.setenv("DCC_MCP_ZBRUSH_REFINE_MAX_FACES", "garbage")
    assert bridge._refine_active_subtool(1, 0, 0)["projected_face_count"] == 20_000_000


def test_bridge_refine_restores_sliders_when_a_divide_fails(monkeypatch) -> None:
    bridge = _load_bridge_plugin()
    monkeypatch.delenv("DCC_MCP_ZBRUSH_REFINE_MAX_FACES", raising=False)
    mock_zbc = _plugin_refine_zbc(1_000)
    mock_zbc.press.side_effect = RuntimeError("divide failed")
    bridge._import_zbc = lambda: mock_zbc

    with pytest.raises(RuntimeError, match="divide failed"):
        bridge._refine_active_subtool(2, 12, 1.5)

    assert mock_zbc.set.call_args_list == [
        call("Tool:Deformation:Polish", 3.0),
        call("Tool:Deformation:Inflate", -2.0),
    ]


def _plugin_remesh_zbc(*, delete_enabled: bool = True) -> MagicMock:
    mock_zbc = MagicMock()
    mock_zbc.exists.return_value = True
    mock_zbc.is_enabled.side_effect = lambda path: path != "Tool:SubTool:Delete" or delete_enabled
    mock_zbc.query_mesh3d.return_value = [5_000_000.0]
    counts = {"subtools": 1}

    def press(path: str) -> None:
        if path == "Tool:SubTool:Duplicate":
            counts["subtools"] += 1
        elif path == "Tool:SubTool:Delete":
            counts["subtools"] -= 1
        elif path == "Tool:Geometry:ZRemesher":
            raise RuntimeError("remesh failed")

    mock_zbc.press.side_effect = press
    mock_zbc.get_subtool_count.side_effect = lambda: counts["subtools"]
    return mock_zbc


def test_bridge_remesh_failure_deletes_the_duplicate() -> None:
    bridge = _load_bridge_plugin()
    mock_zbc = _plugin_remesh_zbc()
    bridge._import_zbc = lambda: mock_zbc

    with pytest.raises(RuntimeError, match="remesh failed"):
        bridge._remesh_active_subtool(50_000, True)

    assert mock_zbc.press.call_args_list[-1] == call("Tool:SubTool:Delete")
    assert mock_zbc.show_actions.call_args_list == [call(0), call(1)]


def test_bridge_remesh_failure_reports_an_undeletable_duplicate() -> None:
    bridge = _load_bridge_plugin()
    bridge._import_zbc = lambda: _plugin_remesh_zbc(delete_enabled=False)

    with pytest.raises(RuntimeError, match="remesh failed; the duplicate subtool could not be removed"):
        bridge._remesh_active_subtool(50_000, True)


def test_bridge_remesh_failure_without_a_duplicate_deletes_nothing() -> None:
    bridge = _load_bridge_plugin()
    mock_zbc = _plugin_remesh_zbc()
    bridge._import_zbc = lambda: mock_zbc

    with pytest.raises(RuntimeError, match="remesh failed"):
        bridge._remesh_active_subtool(50_000, False)

    assert call("Tool:SubTool:Delete") not in mock_zbc.press.call_args_list


def test_discarding_a_duplicate_never_deletes_when_none_was_created() -> None:
    bridge = _load_bridge_plugin()
    mock_zbc = MagicMock()
    mock_zbc.exists.return_value = True
    mock_zbc.is_enabled.return_value = True
    mock_zbc.get_subtool_count.return_value = 3

    assert bridge._discard_duplicate(mock_zbc, 3) is True
    mock_zbc.press.assert_not_called()
