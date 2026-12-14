"""Unit tests for zbrush-import-to-scene skill (no live ZBrush required)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock, call, patch

import yaml

_SKILLS_ROOT = Path(__file__).parent.parent / "src" / "dcc_mcp_zbrush" / "skills"
_SKILL_DIR = "zbrush-import-to-scene"


def _load_script(script_name: str) -> ModuleType:
    path = _SKILLS_ROOT / _SKILL_DIR / "scripts" / script_name
    spec = importlib.util.spec_from_file_location(f"skill_{path.stem}", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_validate_skill_clean() -> None:
    from dcc_mcp_core import validate_skill

    report = validate_skill(str(_SKILLS_ROOT / _SKILL_DIR))
    assert report.is_clean, report.issues


def test_tools_yaml_contract() -> None:
    tools_path = _SKILLS_ROOT / _SKILL_DIR / "tools.yaml"
    data = yaml.safe_load(tools_path.read_text(encoding="utf-8"))
    for tool in data["tools"]:
        assert tool.get("execution") in ("sync", "async")
        assert tool.get("affinity") == "main"
        assert (tools_path.parent / tool["source_file"]).is_file()


def test_tools_yaml_exposes_asset_descriptor_schema() -> None:
    tools_path = _SKILLS_ROOT / _SKILL_DIR / "tools.yaml"
    tool = yaml.safe_load(tools_path.read_text(encoding="utf-8"))["tools"][0]

    assert "inputSchema" not in tool
    assert tool["input_schema"]["required"] == ["asset_id", "variants"]


def test_skill_in_index() -> None:
    index = _SKILLS_ROOT / "SKILLS_INDEX.md"
    text = index.read_text(encoding="utf-8")
    assert _SKILL_DIR in text


class TestImportToSceneSkill:
    def _make_mock_zbc(self, active_path: str = "/ZBrush/desk.ZTL") -> MagicMock:
        mock_zbc = MagicMock()
        mock_zbc.get_active_tool_path.return_value = active_path
        mock_zbc.exists.return_value = True
        mock_zbc.is_enabled.side_effect = lambda path: path == "Tool:SubTool:Duplicate"
        mock_zbc.get_subtool_count.side_effect = [1, 2, 2]
        mock_zbc.get_active_subtool_index.return_value = 1
        return mock_zbc

    def test_successful_obj_import(self, tmp_path) -> None:
        asset_file = tmp_path / "desk.obj"
        asset_file.write_text("# obj placeholder")

        mock_zbc = self._make_mock_zbc("/ZBrush/desk.ZTL")
        lower_res_enabled = iter((True, True, False))
        mock_zbc.is_enabled.side_effect = lambda path: (
            next(lower_res_enabled) if path == "Tool:Geometry:Lower Res" else True
        )
        mod = _load_script("import_to_scene.py")

        with patch(
            "dcc_mcp_zbrush._skill_host.run_in_zbrush",
            lambda embedded, *_a, **_k: embedded(mock_zbc),
        ):
            with patch("dcc_mcp_zbrush.api.with_zbrush", lambda f: f):
                result = mod.import_to_scene(
                    asset_id="arch/desk",
                    variants=[{"local_path": str(asset_file), "format": "obj"}],
                )

        assert result["success"] is True
        assert "desk.ZTL" in result["context"]["imported_nodes"][0]
        mock_zbc.set_next_filename.assert_called_once()
        assert mock_zbc.press.call_args_list == [
            call("Tool:SubTool:Duplicate"),
            call("Tool:Geometry:Lower Res"),
            call("Tool:Geometry:Lower Res"),
            call("Tool:Geometry:Del Higher"),
            call("Tool:Import"),
        ]
        mock_zbc.freeze.assert_not_called()
        extra = result["context"]["extra"]
        assert (extra["subtool_count_before"], extra["subtool_count_after"]) == (1, 2)
        assert extra["imported_subtool"] == {"index": 1, "name": "desk"}

    def test_first_import_uses_empty_tool_without_duplicate(self, tmp_path) -> None:
        asset_file = tmp_path / "desk.obj"
        asset_file.write_text("# obj placeholder")

        mock_zbc = self._make_mock_zbc("/ZBrush/desk.ZTL")
        mock_zbc.exists.return_value = False
        mock_zbc.query_mesh3d.return_value = [0]
        mock_zbc.get_subtool_count.side_effect = [1, 1]
        mod = _load_script("import_to_scene.py")

        with patch(
            "dcc_mcp_zbrush._skill_host.run_in_zbrush",
            lambda embedded, *_a, **_k: embedded(mock_zbc),
        ):
            result = mod.import_to_scene(
                asset_id="arch/desk",
                variants=[{"local_path": str(asset_file), "format": "obj"}],
            )

        assert result["success"] is True
        mock_zbc.press.assert_called_once_with("Tool:Import")
        mock_zbc.is_enabled.assert_not_called()

    def test_duplicate_failure_does_not_overwrite_active_subtool(self, tmp_path) -> None:
        asset_file = tmp_path / "desk.obj"
        asset_file.write_text("# obj placeholder")

        mock_zbc = self._make_mock_zbc()
        mock_zbc.get_subtool_count.side_effect = [1, 1]
        mod = _load_script("import_to_scene.py")

        with patch(
            "dcc_mcp_zbrush._skill_host.run_in_zbrush",
            lambda embedded, *_a, **_k: embedded(mock_zbc),
        ):
            result = mod.import_to_scene(
                asset_id="arch/desk",
                variants=[{"local_path": str(asset_file), "format": "obj"}],
            )

        assert result["success"] is False
        assert result["error"] == "SUBTOOL_CREATE_FAILED"
        mock_zbc.set_next_filename.assert_not_called()
        mock_zbc.press.assert_called_once_with("Tool:SubTool:Duplicate")

    def test_unavailable_duplicate_never_imports_over_the_active_mesh(self, tmp_path) -> None:
        asset_file = tmp_path / "desk.obj"
        asset_file.write_text("# obj placeholder")

        mock_zbc = self._make_mock_zbc()
        mock_zbc.is_enabled.side_effect = None
        mock_zbc.is_enabled.return_value = False
        mock_zbc.query_mesh3d.return_value = [900]
        mod = _load_script("import_to_scene.py")

        with patch(
            "dcc_mcp_zbrush._skill_host.run_in_zbrush",
            lambda embedded, *_a, **_k: embedded(mock_zbc),
        ):
            result = mod.import_to_scene(
                asset_id="arch/desk",
                variants=[{"local_path": str(asset_file), "format": "obj"}],
            )

        assert result["success"] is False
        assert result["error"] == "SUBTOOL_DUPLICATE_UNAVAILABLE"
        mock_zbc.press.assert_not_called()
        mock_zbc.set_next_filename.assert_not_called()

    def test_failed_import_deletes_the_duplicate(self, tmp_path) -> None:
        asset_file = tmp_path / "desk.obj"
        asset_file.write_text("# obj placeholder")

        mock_zbc = self._make_mock_zbc()
        mock_zbc.is_enabled.side_effect = lambda path: path in {"Tool:SubTool:Duplicate", "Tool:SubTool:Delete"}
        mock_zbc.get_subtool_count.side_effect = [1, 2, 2, 1]

        def press(path: str) -> None:
            if path == "Tool:Import":
                raise RuntimeError("importer failed")

        mock_zbc.press.side_effect = press
        mod = _load_script("import_to_scene.py")

        with patch(
            "dcc_mcp_zbrush._skill_host.run_in_zbrush",
            lambda embedded, *_a, **_k: embedded(mock_zbc),
        ):
            result = mod.import_to_scene(
                asset_id="arch/desk",
                variants=[{"local_path": str(asset_file), "format": "obj"}],
            )

        assert result["success"] is False
        assert result["error"] == "IMPORT_FAILED"
        assert result["context"]["extra"]["duplicate_removed"] is True
        assert mock_zbc.press.call_args_list[-1] == call("Tool:SubTool:Delete")

    def test_fbx_path_is_rejected_before_host_dispatch(self, tmp_path) -> None:
        asset_file = tmp_path / "chair.fbx"
        asset_file.write_text("# fbx placeholder")

        mod = _load_script("import_to_scene.py")
        run_in_zbrush = MagicMock()

        with patch("dcc_mcp_zbrush._skill_host.run_in_zbrush", run_in_zbrush):
            with patch("dcc_mcp_zbrush.api.with_zbrush", lambda f: f):
                result = mod.import_to_scene(
                    asset_id="arch/chair",
                    variants=[{"local_path": str(asset_file), "format": "obj"}],
                )

        assert result["success"] is False
        assert result["error"] == "UNSUPPORTED_FORMAT"
        run_in_zbrush.assert_not_called()

    def test_file_not_found_returns_error(self) -> None:
        mod = _load_script("import_to_scene.py")
        mock_zbc = self._make_mock_zbc()

        with patch(
            "dcc_mcp_zbrush._skill_host.run_in_zbrush",
            lambda embedded, *_a, **_k: embedded(mock_zbc),
        ):
            with patch("dcc_mcp_zbrush.api.with_zbrush", lambda f: f):
                result = mod.import_to_scene(
                    asset_id="arch/missing",
                    variants=[{"local_path": "/nonexistent/path/asset.obj", "format": "obj"}],
                )

        assert result["success"] is False
        assert "FILE_NOT_FOUND" in str(result)

    def test_empty_variants_returns_error(self) -> None:
        mod = _load_script("import_to_scene.py")

        with patch("dcc_mcp_zbrush.api.with_zbrush", lambda f: f):
            result = mod.import_to_scene(
                asset_id="arch/empty",
                variants=[],
            )

        assert result["success"] is False
        assert "INVALID_DESCRIPTOR" in str(result)

    def test_preferred_variant_is_picked_first(self, tmp_path) -> None:
        non_preferred = tmp_path / "low.obj"
        non_preferred.write_text("# low")
        preferred = tmp_path / "high.fbx"
        preferred.write_text("# high")

        mock_zbc = self._make_mock_zbc("/ZBrush/low.ZTL")
        mod = _load_script("import_to_scene.py")
        captured: list = []

        def fake_run(embedded, *_a, **_k):
            r = embedded(mock_zbc)
            captured.append(r)
            return r

        with patch("dcc_mcp_zbrush._skill_host.run_in_zbrush", fake_run):
            with patch("dcc_mcp_zbrush.api.with_zbrush", lambda f: f):
                result = mod.import_to_scene(
                    asset_id="arch/highres",
                    variants=[
                        {"local_path": str(non_preferred), "format": "obj", "preferred": False},
                        {"local_path": str(preferred), "format": "fbx", "preferred": True},
                    ],
                )

        assert result["success"] is True
        # Interactive FBX is skipped in favor of the unattended OBJ path.
        call_args = mock_zbc.set_next_filename.call_args[0][0]
        assert "low.obj" in call_args

    def test_pentagon_obj_is_rejected_before_pressing_import(self, tmp_path) -> None:
        """The exact repro from upstream: a five-vertex face opens a Note."""
        asset_file = tmp_path / "pentagon.obj"
        asset_file.write_text(
            "v 0 1 0\nv 0.95 0.31 0\nv 0.59 -0.81 0\nv -0.59 -0.81 0\nv -0.95 0.31 0\nf 1 2 3 4 5\n",
            encoding="utf-8",
        )

        mock_zbc = self._make_mock_zbc()
        mod = _load_script("import_to_scene.py")

        with patch(
            "dcc_mcp_zbrush._skill_host.run_in_zbrush",
            lambda embedded, *_a, **_k: embedded(mock_zbc),
        ):
            with patch("dcc_mcp_zbrush.api.with_zbrush", lambda f: f):
                result = mod.import_to_scene(
                    asset_id="arch/pentagon",
                    variants=[{"local_path": str(asset_file), "format": "obj"}],
                )

        assert result["success"] is False
        assert result["error"] == "OBJ_FACE_TOO_LARGE"
        assert result["context"]["extra"]["preflight"]["oversized"] == [
            {"line": 6, "vertex_count": 5},
        ]
        # The whole point: never reach Tool:Import, so the Note never opens.
        mock_zbc.press.assert_not_called()
        mock_zbc.set_next_filename.assert_not_called()

    def test_pentagon_obj_is_never_sent_to_the_host(self, tmp_path) -> None:
        """The scan runs in the sidecar, so a bad mesh never reaches the bridge."""
        asset_file = tmp_path / "pentagon.obj"
        asset_file.write_text("v 0 0 0\nf 1 2 3 4 5\n", encoding="utf-8")
        mod = _load_script("import_to_scene.py")
        run_in_zbrush = MagicMock()

        with patch("dcc_mcp_zbrush._skill_host.run_in_zbrush", run_in_zbrush):
            result = mod.import_to_scene(
                asset_id="arch/pentagon",
                variants=[{"local_path": str(asset_file), "format": "obj"}],
            )

        assert result["error"] == "OBJ_FACE_TOO_LARGE"
        run_in_zbrush.assert_not_called()

    def test_preflight_runs_before_the_host_call(self, tmp_path) -> None:
        asset_file = tmp_path / "quad.obj"
        asset_file.write_text("v 0 0 0\nf 1 2 3 4\n", encoding="utf-8")
        mod = _load_script("import_to_scene.py")
        order: list[str] = []
        real_scan = mod.scan_obj_oversized_faces

        def scan(path):
            order.append("scan")
            return real_scan(path)

        def run(embedded, method, **kwargs):
            order.append("send")
            return {"success": True, "imported_nodes": ["quad"], "file_path": kwargs["file_path"]}

        with (
            patch.object(mod, "scan_obj_oversized_faces", scan),
            patch("dcc_mcp_zbrush._skill_host.run_in_zbrush", run),
        ):
            result = mod.import_to_scene(
                asset_id="arch/quad",
                variants=[{"local_path": str(asset_file), "format": "obj"}],
            )

        assert result["success"] is True
        assert order == ["scan", "send"]

    def test_quad_obj_still_imports(self, tmp_path) -> None:
        asset_file = tmp_path / "quad.obj"
        asset_file.write_text(
            "v 0 0 0\nv 1 0 0\nv 1 1 0\nv 0 1 0\nf 1 2 3 4\n",
            encoding="utf-8",
        )

        mock_zbc = self._make_mock_zbc("/ZBrush/quad.ZTL")
        mock_zbc.get_subtool_count.side_effect = [1, 2, 2]
        mod = _load_script("import_to_scene.py")

        with patch(
            "dcc_mcp_zbrush._skill_host.run_in_zbrush",
            lambda embedded, *_a, **_k: embedded(mock_zbc),
        ):
            with patch("dcc_mcp_zbrush.api.with_zbrush", lambda f: f):
                result = mod.import_to_scene(
                    asset_id="arch/quad",
                    variants=[{"local_path": str(asset_file), "format": "obj"}],
                )

        assert result["success"] is True
        assert call("Tool:Import") in mock_zbc.press.call_args_list

    def test_unsupported_format_returns_error(self, tmp_path) -> None:
        asset_file = tmp_path / "scene.usd"
        asset_file.write_text("# usd placeholder")

        mock_zbc = self._make_mock_zbc("/ZBrush/scene.ZTL")
        mod = _load_script("import_to_scene.py")

        with patch(
            "dcc_mcp_zbrush._skill_host.run_in_zbrush",
            lambda embedded, *_a, **_k: embedded(mock_zbc),
        ):
            with patch("dcc_mcp_zbrush.api.with_zbrush", lambda f: f):
                result = mod.import_to_scene(
                    asset_id="arch/scene",
                    variants=[{"local_path": str(asset_file), "format": "usd"}],
                )

        assert result["success"] is False
        assert result["error"] == "UNSUPPORTED_FORMAT"
        mock_zbc.press.assert_not_called()
