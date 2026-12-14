"""Skill package validation and script unit tests (no live ZBrush required)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock, call, patch

import pytest
import yaml

_SKILLS_ROOT = Path(__file__).parent.parent / "src" / "dcc_mcp_zbrush" / "skills"
_SKILL_DIRS = (
    "zbrush-scripting",
    "zbrush-scene",
    "zbrush-subtool",
    "zbrush-brush",
    "zbrush-viewport",
    "zbrush-interchange",
    "zbrush-import-to-scene",
    "zbrush-dialog",
)
# Sidecar-only skills never call zbrush.commands and must run while a note
# blocks the ZBrush main thread; routing them there would queue them behind
# the very note they answer.
_SIDECAR_ONLY_SKILLS = frozenset({"zbrush-dialog"})


def _load_script(skill_name: str, script_name: str) -> ModuleType:
    path = _SKILLS_ROOT / skill_name / "scripts" / script_name
    spec = importlib.util.spec_from_file_location(f"skill_{path.stem}", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("skill_dir", _SKILL_DIRS)
def test_validate_skill_clean(skill_dir: str) -> None:
    from dcc_mcp_core import validate_skill

    report = validate_skill(str(_SKILLS_ROOT / skill_dir))
    assert report.is_clean, report.issues


@pytest.mark.parametrize("skill_dir", _SKILL_DIRS)
def test_tools_yaml_contract(skill_dir: str) -> None:
    tools_path = _SKILLS_ROOT / skill_dir / "tools.yaml"
    data = yaml.safe_load(tools_path.read_text(encoding="utf-8"))
    for tool in data["tools"]:
        assert tool.get("execution") in ("sync", "async")
        # ZBrush Python APIs are host-bound, so every tool must declare main.
        # The field describes where the work has to run, not where the handler
        # lives: the sidecar process marshals the call into the host.
        expected = "any" if skill_dir in _SIDECAR_ONLY_SKILLS else "main"
        assert tool.get("affinity") == expected
        assert (tools_path.parent / tool["source_file"]).is_file()
        assert "inputSchema" not in tool
        assert tool["input_schema"]["type"] == "object"
        for outcome in tool.get("next-tools", {}).values():
            assert all(isinstance(tool_name, str) for tool_name in outcome)


def test_skills_index_exists() -> None:
    index = _SKILLS_ROOT / "SKILLS_INDEX.md"
    text = index.read_text(encoding="utf-8")
    for skill in _SKILL_DIRS:
        assert skill in text


def test_quiet_ui_actions_restore_feedback_and_normalize_subtool_paths() -> None:
    from dcc_mcp_zbrush._skill_host import quiet_ui_actions, run_quiet_ui, subtool_name_from_path

    mock_zbc = MagicMock()
    with pytest.raises(RuntimeError, match="stop"):
        with quiet_ui_actions(mock_zbc):
            raise RuntimeError("stop")

    assert mock_zbc.show_actions.call_args_list == [call(0), call(1)]

    action = MagicMock()
    mock_zbc.show_actions.reset_mock()
    run_quiet_ui(mock_zbc, action)

    action.assert_called_once_with()
    mock_zbc.freeze.assert_not_called()
    assert mock_zbc.show_actions.call_args_list == [call(0), call(1)]
    assert subtool_name_from_path(r"F:\models\horse_statue_01") == "horse_statue_01"
    assert subtool_name_from_path("/ZBrush/marble_bust_01") == "marble_bust_01"


def test_run_in_zbrush_can_return_a_domain_failure() -> None:
    from dcc_mcp_zbrush._skill_host import run_in_zbrush

    failure = {"success": False, "error": "UVS_MISSING", "uv_bounds": [0.0, 0.0, 0.0, 0.0]}
    bridge = MagicMock()
    bridge.call.return_value = failure
    with (
        patch("dcc_mcp_zbrush._version_probe.is_zbrush_available", return_value=False),
        patch("dcc_mcp_zbrush.api.get_bridge", return_value=bridge),
    ):
        assert run_in_zbrush(lambda _zbc: {}, "bake", allow_domain_failure=True) == failure
        with pytest.raises(RuntimeError, match="UVS_MISSING"):
            run_in_zbrush(lambda _zbc: {}, "bake")


def test_pack_plugin_builds_zip(tmp_path) -> None:
    import importlib.util

    pack_path = Path(__file__).parent.parent / "tools" / "pack_plugin.py"
    spec = importlib.util.spec_from_file_location("pack_plugin", pack_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    output = mod.pack_plugin(tmp_path, "0.2.0")
    assert output.is_file()
    assert output.name == "dcc-mcp-zbrush-plugin-0.2.0.zip"


class TestListSubtoolsSkill:
    def test_with_mock_zbc(self) -> None:
        mod = _load_script("zbrush-scene", "list_subtools.py")
        mock_zbc = MagicMock()
        mock_zbc.get_subtool_count.return_value = 2
        mock_zbc.get_subtool_status.side_effect = [0x01, 0x00]

        with patch(
            "dcc_mcp_zbrush._skill_host.run_in_zbrush",
            lambda embedded, *_a, **_k: embedded(mock_zbc),
        ):
            with patch("dcc_mcp_zbrush.api.with_zbrush", lambda f: f):
                result = mod.list_subtools()

        assert result["success"] is True
        assert result["context"]["count"] == 2


def test_refine_active_subtool_uses_typed_zbrush_operations() -> None:
    mod = _load_script("zbrush-subtool", "refine_active_subtool.py")
    mock_zbc = MagicMock()
    mock_zbc.get_active_tool_path.return_value = "/ZBrush/signal_forge.ZTL"
    mock_zbc.query_mesh3d.return_value = [1_000.0]
    mock_zbc.get.side_effect = lambda path: {"Tool:Deformation:Polish": 3.0, "Tool:Deformation:Inflate": -2.0}[path]

    with patch(
        "dcc_mcp_zbrush._skill_host.run_in_zbrush",
        lambda embedded, *_a, **_k: embedded(mock_zbc),
    ):
        result = mod.refine_active_subtool(
            subdivision_levels=2,
            polish=12,
            inflate=1.5,
        )

    assert result["success"] is True
    assert mock_zbc.press.call_args_list == [
        call("Tool:Geometry:Divide"),
        call("Tool:Geometry:Divide"),
    ]
    assert mock_zbc.set.call_args_list == [
        call("Tool:Deformation:Polish", 12.0),
        call("Tool:Deformation:Inflate", 1.5),
        call("Tool:Deformation:Polish", 3.0),
        call("Tool:Deformation:Inflate", -2.0),
    ]


def test_inspect_active_mesh_returns_machine_comparable_metrics() -> None:
    mod = _load_script("zbrush-subtool", "inspect_active_mesh.py")
    mock_zbc = MagicMock()
    mock_zbc.query_mesh3d.side_effect = lambda property_id: {
        0: [12_345.0],
        1: [24_678.0],
        2: [-1.0, -2.0, -3.0, 1.0, 2.0, 3.0],
        3: [0.0, 0.0, 1.0, 1.0],
        8: [42.5],
    }[property_id]
    mock_zbc.is_polymesh3d_solid.return_value = True
    mock_zbc.get_active_tool_path.return_value = "/ZBrush/asset.ZTL"

    with patch(
        "dcc_mcp_zbrush._skill_host.run_in_zbrush",
        lambda embedded, *_a, **_k: embedded(mock_zbc),
    ):
        result = mod.inspect_active_mesh()

    assert result["success"] is True
    assert result["context"]["point_count"] == 12_345
    assert result["context"]["face_count"] == 24_678
    assert result["context"]["has_uvs"] is True
    assert result["context"]["bounds"] == [-1.0, -2.0, -3.0, 1.0, 2.0, 3.0]


def test_remesh_active_subtool_duplicates_and_reports_face_counts() -> None:
    mod = _load_script("zbrush-subtool", "remesh_active_subtool.py")
    mock_zbc = MagicMock()
    mock_zbc.exists.return_value = True
    mock_zbc.query_mesh3d.side_effect = ([5_000_000.0], [48_672.0])
    mock_zbc.get_active_tool_path.return_value = "/ZBrush/Fantasy Dragon remeshed"

    with patch(
        "dcc_mcp_zbrush._skill_host.run_in_zbrush",
        lambda embedded, *_a, **_k: embedded(mock_zbc),
    ):
        result = mod.remesh_active_subtool(target_face_count=50_000, duplicate=True)

    assert result["success"] is True
    assert result["context"]["face_count_before"] == 5_000_000
    assert result["context"]["face_count_after"] == 48_672
    assert result["context"]["target_face_count"] == 50_000
    assert mock_zbc.press.call_args_list == [
        call("Tool:SubTool:Duplicate"),
        call("Tool:Geometry:ZRemesher"),
    ]
    mock_zbc.set.assert_called_once_with("Tool:Geometry:ZRemesher:Target Polygons Count", 50.0)
    assert mock_zbc.show_actions.call_args_list == [call(0), call(1)]


def test_bake_active_subtool_map_reports_missing_uvs(tmp_path) -> None:
    mod = _load_script("zbrush-subtool", "bake_active_subtool_map.py")
    mock_zbc = MagicMock()
    mock_zbc.query_mesh3d.return_value = [0.0, 0.0, 0.0, 0.0]

    with patch(
        "dcc_mcp_zbrush._skill_host.run_in_zbrush",
        lambda embedded, *_a, **_k: embedded(mock_zbc),
    ):
        result = mod.bake_active_subtool_map(
            map_type="normal",
            output_path=str(tmp_path / "normal.tif"),
        )

    assert result["success"] is False
    assert result["error"] == "UVS_MISSING"
    mock_zbc.create_normal_map.assert_not_called()


def test_bake_active_subtool_map_uses_native_create_controls_and_restores_settings(tmp_path) -> None:
    mod = _load_script("zbrush-subtool", "bake_active_subtool_map.py")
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
    lower_res_enabled = iter((True, False))
    mock_zbc.is_enabled.side_effect = lambda path: (
        next(lower_res_enabled) if path == "Tool:Geometry:Lower Res" else True
    )
    state: dict[str, str] = {}
    mock_zbc.set_next_filename.side_effect = lambda path: state.update(path=path)

    def press(item_path: str) -> None:
        if item_path == "Texture:Export":
            Path(state["path"]).write_bytes(b"normal-map")

    mock_zbc.press.side_effect = press

    with patch(
        "dcc_mcp_zbrush._skill_host.run_in_zbrush",
        lambda embedded, *_a, **_k: embedded(mock_zbc),
    ):
        result = mod.bake_active_subtool_map(
            map_type="normal",
            output_path=str(output_path),
            width=1024,
            height=1024,
            border=8,
        )

    assert result["success"] is True
    assert output_path.read_bytes() == b"normal-map"
    mock_zbc.create_normal_map.assert_not_called()
    assert call("Tool:Normal Map:Create NormalMap") in mock_zbc.press.call_args_list
    assert mock_zbc.set.call_args_list[-4:] == [
        call("Tool:UV Map:UV Map Size", 2048.0),
        call("Tool:UV Map:UV Map Border", 4.0),
        call("Tool:Normal Map:SmoothUV", 0.0),
        call("Tool:Normal Map:Tangent", 0.0),
    ]


def test_create_wrinkle_brush_saves_non_empty_zbp_quietly(tmp_path) -> None:
    mod = _load_script("zbrush-brush", "wrinkle_brush.py")
    output = tmp_path / "WrinkleCrease.ZBP"
    mock_zbc = MagicMock()
    mock_zbc.exists.return_value = True
    mock_zbc.get.side_effect = lambda path: mod._SETTINGS[path]
    state: dict[str, str] = {}
    mock_zbc.set_next_filename.side_effect = lambda path: state.update(path=path)

    def press(item_path: str) -> None:
        if item_path == "Brush:Save As":
            Path(state["path"]).write_bytes(b"zbp")

    mock_zbc.press.side_effect = press
    with patch(
        "dcc_mcp_zbrush._skill_host.run_in_zbrush",
        lambda embedded, *_a, **_k: embedded(mock_zbc),
    ):
        result = mod.create_wrinkle_brush(output_path=str(output))

    assert result["success"] is True
    assert output.read_bytes() == b"zbp"
    assert mock_zbc.show_actions.call_args_list == [call(0), call(1)]
    assert call("Brush:DamStandard") in mock_zbc.press.call_args_list
    assert call("Brush:Clone") in mock_zbc.press.call_args_list


def test_load_wrinkle_brush_reapplies_global_draw_settings(tmp_path) -> None:
    mod = _load_script("zbrush-brush", "wrinkle_brush.py")
    brush = tmp_path / "WrinkleCrease.ZBP"
    brush.write_bytes(b"zbp")
    mock_zbc = MagicMock()
    mock_zbc.exists.return_value = True
    mock_zbc.get.side_effect = lambda path: mod._SETTINGS[path]
    with patch(
        "dcc_mcp_zbrush._skill_host.run_in_zbrush",
        lambda embedded, *_a, **_k: embedded(mock_zbc),
    ):
        result = mod.load_wrinkle_brush(brush_path=str(brush))

    assert result["success"] is True
    mock_zbc.set_next_filename.assert_called_once_with(str(brush))
    assert call("Brush:Load Brush") in mock_zbc.press.call_args_list
    assert call("Draw:Z Intensity", 18.0) in mock_zbc.set.call_args_list
    assert call("Draw:Focal Shift", -70.0) in mock_zbc.set.call_args_list


def _polyframe_sets(mock_zbc: MagicMock) -> list:
    return [item for item in mock_zbc.set.call_args_list if item.args[0] == "Transform:PolyF"]


def test_capture_turntable_exports_frames_and_restores_transform(tmp_path) -> None:
    mod = _load_script("zbrush-viewport", "capture_turntable.py")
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
    with patch(
        "dcc_mcp_zbrush._skill_host.run_in_zbrush",
        lambda embedded, *_a, **_k: embedded(mock_zbc),
    ):
        result = mod.capture_turntable(
            output_dir=str(tmp_path),
            angles=[0, 90],
            prefix="dragon",
            polyframe=True,
        )

    assert result["success"] is True
    assert [frame["angle"] for frame in result["context"]["frames"]] == [0.0, 90.0]
    assert (tmp_path / "dragon-000.psd").read_bytes() == b"psd"
    assert (tmp_path / "dragon-001.psd").read_bytes() == b"psd"
    assert mock_zbc.set_transform.call_args_list[-1] == call(*base_transform)
    assert _polyframe_sets(mock_zbc) == [call("Transform:PolyF", 1), call("Transform:PolyF", 0)]
    mock_zbc.press_key.assert_not_called()
    assert mock_zbc.show_actions.call_args_list == [call(0), call(1)]


def test_capture_turntable_rejects_capture_outside_edit_mode(tmp_path) -> None:
    mod = _load_script("zbrush-viewport", "capture_turntable.py")
    mock_zbc = MagicMock()
    mock_zbc.exists.return_value = True
    mock_zbc.get.return_value = 0
    with patch(
        "dcc_mcp_zbrush._skill_host.run_in_zbrush",
        lambda embedded, *_a, **_k: embedded(mock_zbc),
    ):
        result = mod.capture_turntable(output_dir=str(tmp_path), angles=[0])

    assert result["success"] is False
    assert result["error"] == "EDIT_MODE_REQUIRED"
    mock_zbc.get_transform.assert_not_called()
    mock_zbc.set_next_filename.assert_not_called()


def test_capture_turntable_restores_polyframe_after_export_failure(tmp_path) -> None:
    mod = _load_script("zbrush-viewport", "capture_turntable.py")
    mock_zbc = MagicMock()
    mock_zbc.exists.return_value = True
    mock_zbc.get.side_effect = lambda item_path: 0 if item_path == "Transform:PolyF" else 1
    base_transform = [480.0, 360.0, 0.0, 300.0, 300.0, 300.0, 5.0, 10.0, 175.0]
    mock_zbc.get_transform.return_value = base_transform

    with pytest.raises(RuntimeError, match="did not export"):
        mod._capture(mock_zbc, str(tmp_path), [0.0], "dragon", False, True)

    assert mock_zbc.set_transform.call_args_list[-1] == call(*base_transform)
    assert _polyframe_sets(mock_zbc) == [call("Transform:PolyF", 1), call("Transform:PolyF", 0)]
    mock_zbc.press_key.assert_not_called()


def test_capture_turntable_keeps_polyframe_that_was_already_on(tmp_path) -> None:
    mod = _load_script("zbrush-viewport", "capture_turntable.py")
    mock_zbc = MagicMock()
    mock_zbc.exists.return_value = True
    mock_zbc.get.return_value = 1
    mock_zbc.get_transform.return_value = [0.0] * 9

    with pytest.raises(RuntimeError, match="did not export"):
        mod._capture(mock_zbc, str(tmp_path), [0.0], "dragon", False, True)

    assert _polyframe_sets(mock_zbc) == [call("Transform:PolyF", 1), call("Transform:PolyF", 1)]


def test_capture_turntable_never_touches_polyframe_when_not_requested(tmp_path) -> None:
    mod = _load_script("zbrush-viewport", "capture_turntable.py")
    mock_zbc = MagicMock()
    mock_zbc.exists.return_value = True
    mock_zbc.get.return_value = 1
    mock_zbc.get_transform.return_value = [0.0] * 9

    with pytest.raises(RuntimeError, match="did not export"):
        mod._capture(mock_zbc, str(tmp_path), [0.0], "dragon", False, False)

    assert _polyframe_sets(mock_zbc) == []
    mock_zbc.press_key.assert_not_called()


def test_capture_turntable_requires_the_polyframe_control(tmp_path) -> None:
    mod = _load_script("zbrush-viewport", "capture_turntable.py")
    mock_zbc = MagicMock()
    mock_zbc.exists.side_effect = lambda item_path: item_path != "Transform:PolyF"

    with pytest.raises(RuntimeError, match="Transform:PolyF"):
        mod._capture(mock_zbc, str(tmp_path), [0.0], "dragon", False, True)

    mock_zbc.press_key.assert_not_called()
    mock_zbc.set_transform.assert_not_called()


def test_capture_turntable_timeout_scales_with_frame_count() -> None:
    mod = _load_script("zbrush-viewport", "capture_turntable.py")
    assert mod._frame_timeout(1) == 60.0
    assert mod._frame_timeout(12) == 180.0
    assert mod._frame_timeout(72) == 1080.0


def test_capture_turntable_passes_the_scaled_timeout_to_the_bridge(tmp_path) -> None:
    mod = _load_script("zbrush-viewport", "capture_turntable.py")
    seen: dict = {}

    def run(_embedded, method, **kwargs):
        seen.update(method=method, **kwargs)
        return {"frames": [], "output_dir": str(tmp_path)}

    with patch("dcc_mcp_zbrush._skill_host.run_in_zbrush", run):
        mod.capture_turntable(output_dir=str(tmp_path), angles=list(range(72)))

    assert seen["method"] == "capture_turntable"
    assert seen["bridge_timeout"] == 1080.0


def test_run_in_zbrush_forwards_a_bridge_timeout() -> None:
    from dcc_mcp_zbrush._skill_host import run_in_zbrush

    bridge = MagicMock()
    bridge.call.return_value = {"ok": True}
    with (
        patch("dcc_mcp_zbrush._version_probe.is_zbrush_available", return_value=False),
        patch("dcc_mcp_zbrush.api.get_bridge", return_value=bridge),
    ):
        run_in_zbrush(lambda _zbc: {}, "capture_turntable", bridge_timeout=900.0, prefix="a")
        bridge.call.assert_called_with("capture_turntable", timeout=900.0, prefix="a")
        run_in_zbrush(lambda _zbc: {}, "get_scene_info")
        bridge.call.assert_called_with("get_scene_info")


def test_bake_tool_schema_exposes_overwrite_defaulting_to_false() -> None:
    data = yaml.safe_load((_SKILLS_ROOT / "zbrush-subtool" / "tools.yaml").read_text(encoding="utf-8"))
    bake = next(tool for tool in data["tools"] if tool["name"] == "bake_active_subtool_map")

    assert bake["input_schema"]["properties"]["overwrite"] == {
        "type": "boolean",
        "default": False,
        "description": "Replace an existing file at output_path. Off by default.",
    }
    assert "overwrite" not in bake["input_schema"].get("required", [])


def test_bake_active_subtool_map_refuses_an_existing_output_unless_overwrite(tmp_path) -> None:
    mod = _load_script("zbrush-subtool", "bake_active_subtool_map.py")
    output_path = tmp_path / "normal.tif"
    output_path.write_bytes(b"original")
    mock_zbc = MagicMock()

    with patch(
        "dcc_mcp_zbrush._skill_host.run_in_zbrush",
        lambda embedded, *_a, **_k: embedded(mock_zbc),
    ):
        result = mod.bake_active_subtool_map(map_type="normal", output_path=str(output_path))

    assert result["success"] is False
    assert result["error"] == "OUTPUT_EXISTS"
    assert output_path.read_bytes() == b"original"
    mock_zbc.press.assert_not_called()


def test_bake_active_subtool_map_forwards_overwrite_to_the_bridge(tmp_path) -> None:
    mod = _load_script("zbrush-subtool", "bake_active_subtool_map.py")
    seen: dict = {}

    def run(_embedded, method, **kwargs):
        seen.update(method=method, **kwargs)
        return {"map_type": "normal", "output_path": kwargs["output_path"]}

    with patch("dcc_mcp_zbrush._skill_host.run_in_zbrush", run):
        mod.bake_active_subtool_map(map_type="normal", output_path=str(tmp_path / "n.tif"), overwrite=True)
        assert seen["overwrite"] is True
        mod.bake_active_subtool_map(map_type="normal", output_path=str(tmp_path / "n.tif"))
        assert seen["overwrite"] is False


def test_bake_active_subtool_map_stops_lowering_at_the_cap(tmp_path) -> None:
    mod = _load_script("zbrush-subtool", "bake_active_subtool_map.py")
    mock_zbc = MagicMock()
    mock_zbc.exists.return_value = True
    mock_zbc.is_enabled.return_value = True
    mock_zbc.query_mesh3d.return_value = [0.0, 0.0, 1.0, 1.0]
    mock_zbc.get.return_value = 1.0

    with pytest.raises(RuntimeError, match="Lower Res did not finish after 16 presses"):
        mod._bake(mock_zbc, "normal", str(tmp_path / "normal.tif"), 512, 512, True, 8)

    presses = [item.args[0] for item in mock_zbc.press.call_args_list]
    assert presses.count("Tool:Geometry:Lower Res") == 16
    assert presses.count("Tool:Geometry:Higher Res") == 16


def test_bake_active_subtool_map_failed_restore_does_not_mask_the_bake_error(tmp_path) -> None:
    mod = _load_script("zbrush-subtool", "bake_active_subtool_map.py")
    mock_zbc = MagicMock()
    mock_zbc.exists.return_value = True
    lower_res_enabled = iter((True, False))
    mock_zbc.is_enabled.side_effect = lambda path: (
        next(lower_res_enabled) if path == "Tool:Geometry:Lower Res" else path != "Tool:Geometry:Higher Res"
    )
    mock_zbc.query_mesh3d.return_value = [0.0, 0.0, 1.0, 1.0]
    mock_zbc.get.return_value = 1.0

    def press(item_path: str) -> None:
        if item_path == "Texture:Export":
            raise RuntimeError("export failed")

    mock_zbc.press.side_effect = press

    with pytest.raises(RuntimeError, match="export failed") as caught:
        mod._bake(mock_zbc, "normal", str(tmp_path / "normal.tif"), 512, 512, True, 8)

    assert "could not restore the original subdivision level" in str(caught.value.__cause__)


def _refine_zbc(face_count: float) -> MagicMock:
    mock_zbc = MagicMock()
    mock_zbc.query_mesh3d.return_value = [face_count]
    mock_zbc.get.side_effect = lambda path: {"Tool:Deformation:Polish": 3.0, "Tool:Deformation:Inflate": -2.0}[path]
    return mock_zbc


def test_refine_active_subtool_refuses_a_result_over_the_face_ceiling(monkeypatch) -> None:
    mod = _load_script("zbrush-subtool", "refine_active_subtool.py")
    monkeypatch.delenv("DCC_MCP_ZBRUSH_REFINE_MAX_FACES", raising=False)
    mock_zbc = _refine_zbc(6_000_000)

    with patch(
        "dcc_mcp_zbrush._skill_host.run_in_zbrush",
        lambda embedded, *_a, **_k: embedded(mock_zbc),
    ):
        result = mod.refine_active_subtool(subdivision_levels=1, polish=5)

    assert result["success"] is False
    assert result["error"] == "REFINE_TOO_LARGE"
    assert result["context"]["projected_face_count"] == 24_000_000
    assert result["context"]["max_face_count"] == 20_000_000
    mock_zbc.press.assert_not_called()
    mock_zbc.set.assert_not_called()


def test_refine_active_subtool_allows_exactly_the_ceiling(monkeypatch) -> None:
    mod = _load_script("zbrush-subtool", "refine_active_subtool.py")
    monkeypatch.delenv("DCC_MCP_ZBRUSH_REFINE_MAX_FACES", raising=False)
    mock_zbc = _refine_zbc(5_000_000)

    result = mod._refine(mock_zbc, 1, 0, 0)

    assert result["projected_face_count"] == 20_000_000
    assert mock_zbc.press.call_args_list == [call("Tool:Geometry:Divide")]


def test_refine_face_ceiling_is_configurable(monkeypatch) -> None:
    mod = _load_script("zbrush-subtool", "refine_active_subtool.py")
    monkeypatch.setenv("DCC_MCP_ZBRUSH_REFINE_MAX_FACES", "1000")
    mock_zbc = _refine_zbc(300)

    result = mod._refine(mock_zbc, 2, 0, 0)

    assert result["error"] == "REFINE_TOO_LARGE"
    assert result["projected_face_count"] == 4_800
    mock_zbc.press.assert_not_called()


def test_refine_restores_sliders_when_a_divide_fails(monkeypatch) -> None:
    mod = _load_script("zbrush-subtool", "refine_active_subtool.py")
    monkeypatch.delenv("DCC_MCP_ZBRUSH_REFINE_MAX_FACES", raising=False)
    mock_zbc = _refine_zbc(1_000)
    mock_zbc.press.side_effect = RuntimeError("divide failed")

    with pytest.raises(RuntimeError, match="divide failed"):
        mod._refine(mock_zbc, 2, 12, 1.5)

    assert mock_zbc.set.call_args_list == [
        call("Tool:Deformation:Polish", 3.0),
        call("Tool:Deformation:Inflate", -2.0),
    ]


def test_refine_leaves_sliders_alone_when_no_deformation_is_requested(monkeypatch) -> None:
    mod = _load_script("zbrush-subtool", "refine_active_subtool.py")
    monkeypatch.delenv("DCC_MCP_ZBRUSH_REFINE_MAX_FACES", raising=False)
    mock_zbc = _refine_zbc(1_000)

    mod._refine(mock_zbc, 1, 0, 0)

    mock_zbc.get.assert_not_called()
    mock_zbc.set.assert_not_called()


def test_refine_tool_declares_a_timeout_hint() -> None:
    data = yaml.safe_load((_SKILLS_ROOT / "zbrush-subtool" / "tools.yaml").read_text(encoding="utf-8"))
    refine = next(tool for tool in data["tools"] if tool["name"] == "refine_active_subtool")

    assert refine["timeout_hint_secs"] == 600


def _remesh_zbc(*, delete_enabled: bool = True) -> MagicMock:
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


def test_remesh_failure_deletes_the_duplicate_it_created() -> None:
    mod = _load_script("zbrush-subtool", "remesh_active_subtool.py")
    mock_zbc = _remesh_zbc()

    with pytest.raises(RuntimeError, match="remesh failed"):
        mod._remesh(mock_zbc, 50_000, True)

    assert mock_zbc.press.call_args_list[-1] == call("Tool:SubTool:Delete")
    assert mock_zbc.show_actions.call_args_list == [call(0), call(1)]


def test_remesh_failure_reports_a_duplicate_it_could_not_delete() -> None:
    mod = _load_script("zbrush-subtool", "remesh_active_subtool.py")
    mock_zbc = _remesh_zbc(delete_enabled=False)

    with pytest.raises(RuntimeError, match="remesh failed; the duplicate subtool could not be removed"):
        mod._remesh(mock_zbc, 50_000, True)


def test_remesh_failure_without_a_duplicate_deletes_nothing() -> None:
    mod = _load_script("zbrush-subtool", "remesh_active_subtool.py")
    mock_zbc = _remesh_zbc()

    with pytest.raises(RuntimeError, match="remesh failed"):
        mod._remesh(mock_zbc, 50_000, False)

    assert call("Tool:SubTool:Delete") not in mock_zbc.press.call_args_list


def test_export_tool_schema_has_overwrite_and_a_timeout_hint() -> None:
    data = yaml.safe_load((_SKILLS_ROOT / "zbrush-interchange" / "tools.yaml").read_text(encoding="utf-8"))
    export = next(tool for tool in data["tools"] if tool["name"] == "export_active_subtool_obj")

    assert export["timeout_hint_secs"] == 300
    assert export["input_schema"]["required"] == ["output_path"]
    assert export["input_schema"]["properties"]["overwrite"]["default"] is False


def _export_zbc(content: bytes = b"o asset\n") -> MagicMock:
    mock_zbc = MagicMock()
    mock_zbc.get_active_tool_path.return_value = "/ZBrush/asset"
    state: dict[str, str] = {}
    mock_zbc.set_next_filename.side_effect = lambda path: state.update(path=path)

    def press(item_path: str) -> None:
        if item_path == "Tool:Export" and content:
            Path(state["path"]).write_bytes(content)

    mock_zbc.press.side_effect = press
    return mock_zbc


def _export(mod, mock_zbc, **kwargs):
    with patch(
        "dcc_mcp_zbrush._skill_host.run_in_zbrush",
        lambda embedded, *_a, **_k: embedded(mock_zbc),
    ):
        return mod.export_active_subtool_obj(**kwargs)


def test_export_active_subtool_obj_writes_through_a_staging_file(tmp_path) -> None:
    mod = _load_script("zbrush-interchange", "export_active_subtool_obj.py")
    output_path = tmp_path / "asset.obj"

    result = _export(mod, _export_zbc(), output_path=str(output_path))

    assert result["success"] is True
    assert result["context"]["bytes"] == len(b"o asset\n")
    assert [item.name for item in tmp_path.iterdir()] == ["asset.obj"]


def test_export_active_subtool_obj_validates_the_path(tmp_path) -> None:
    mod = _load_script("zbrush-interchange", "export_active_subtool_obj.py")
    mock_zbc = _export_zbc()

    assert _export(mod, mock_zbc, output_path="asset.obj")["error"] == "OUTPUT_PATH_NOT_ABSOLUTE"
    assert _export(mod, mock_zbc, output_path=str(tmp_path / "asset.fbx"))["error"] == "UNSUPPORTED_FORMAT"
    assert _export(mod, mock_zbc, output_path=str(tmp_path / "gone" / "asset.obj"))["error"] == "OUTPUT_DIR_MISSING"
    mock_zbc.press.assert_not_called()


def test_export_active_subtool_obj_refuses_overwrite_unless_asked(tmp_path) -> None:
    mod = _load_script("zbrush-interchange", "export_active_subtool_obj.py")
    output_path = tmp_path / "asset.obj"
    output_path.write_bytes(b"original")

    refused = _export(mod, _export_zbc(b"new"), output_path=str(output_path))
    replaced = _export(mod, _export_zbc(b"new"), output_path=str(output_path), overwrite=True)

    assert refused["success"] is False
    assert refused["error"] == "OUTPUT_EXISTS"
    assert replaced["success"] is True
    assert output_path.read_bytes() == b"new"


def test_export_active_subtool_obj_fails_when_nothing_was_written(tmp_path) -> None:
    mod = _load_script("zbrush-interchange", "export_active_subtool_obj.py")
    output_path = tmp_path / "asset.obj"

    result = _export(mod, _export_zbc(b""), output_path=str(output_path))

    assert result["success"] is False
    assert result["error"] == "EXPORT_FAILED"
    assert not output_path.exists()
    assert list(tmp_path.iterdir()) == []
