"""execute_python is not exposed unless the operator opts in explicitly."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml

_PACKAGE_ROOT = Path(__file__).parent.parent / "src" / "dcc_mcp_zbrush"
_SKILLS_ROOT = _PACKAGE_ROOT / "skills"
_OPTIN_ROOT = _PACKAGE_ROOT / "optin_skills"
_ENV = "DCC_MCP_ZBRUSH_ALLOW_EXECUTE_PYTHON"


def _tool_names(skills_root: Path) -> list[str]:
    names: list[str] = []
    for tools_yaml in skills_root.glob("*/tools.yaml"):
        names.extend(tool["name"] for tool in yaml.safe_load(tools_yaml.read_text(encoding="utf-8"))["tools"])
    return names


def _load_execute_python_script():
    path = _OPTIN_ROOT / "zbrush-execute-python" / "scripts" / "execute_python.py"
    spec = importlib.util.spec_from_file_location("optin_execute_python", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_default_tool_list_has_no_execute_python() -> None:
    assert "execute_python" not in _tool_names(_SKILLS_ROOT)
    assert _tool_names(_OPTIN_ROOT) == ["execute_python"]


def test_minimal_mode_is_scene_plus_session_info_only() -> None:
    from dcc_mcp_zbrush._skill_loader import (
        EXECUTE_PYTHON_SKILL,
        MINIMAL_SKILLS,
        build_minimal_mode_config,
        build_minimal_mode_for_stages,
    )

    assert set(MINIMAL_SKILLS) == {"zbrush-scripting", "zbrush-scene"}
    scripting_tools = yaml.safe_load((_SKILLS_ROOT / "zbrush-scripting" / "tools.yaml").read_text(encoding="utf-8"))
    assert [tool["name"] for tool in scripting_tools["tools"]] == ["get_session_info"]
    assert EXECUTE_PYTHON_SKILL not in build_minimal_mode_config().skills
    for stages in (["bootstrap"], ["scene"], ["bootstrap", "scene", "recovery"]):
        assert EXECUTE_PYTHON_SKILL not in build_minimal_mode_for_stages(stages).skills


def test_opt_in_skill_is_not_a_search_path_by_default(monkeypatch) -> None:
    from dcc_mcp_zbrush.server import optin_skill_paths

    monkeypatch.delenv(_ENV, raising=False)
    assert optin_skill_paths() == []
    monkeypatch.setenv(_ENV, "0")
    assert optin_skill_paths() == []
    monkeypatch.setenv(_ENV, "1")
    assert optin_skill_paths() == [str(_OPTIN_ROOT)]


def _server_with_loader():
    from dcc_mcp_zbrush.server import ZBrushMcpServer

    server = ZBrushMcpServer.__new__(ZBrushMcpServer)
    server._handle = object()
    server._server = MagicMock()
    server._server.load_skill.return_value = ["execute_python"]
    return server


def test_load_skill_refuses_execute_python_by_default(monkeypatch) -> None:
    from dcc_mcp_zbrush.server import SkillNotPermittedError

    monkeypatch.delenv(_ENV, raising=False)
    server = _server_with_loader()

    with pytest.raises(SkillNotPermittedError, match=_ENV):
        server.load_skill("zbrush-execute-python")

    server._server.load_skill.assert_not_called()
    assert server.load_skill("zbrush-scene") == ["execute_python"]


def test_load_skill_allows_execute_python_with_the_opt_in(monkeypatch) -> None:
    monkeypatch.setenv(_ENV, "1")
    server = _server_with_loader()

    assert server.load_skill("zbrush-execute-python") == ["execute_python"]
    server._server.load_skill.assert_called_once_with("zbrush-execute-python")


def test_tool_script_refuses_to_run_without_the_opt_in(monkeypatch) -> None:
    monkeypatch.delenv(_ENV, raising=False)
    module = _load_execute_python_script()

    with patch("dcc_mcp_zbrush._version_probe.is_zbrush_available") as available:
        result = module.execute_python("result = 1")

    assert result["success"] is False
    assert result["error"] == "EXECUTE_PYTHON_DISABLED"
    available.assert_not_called()


def test_tool_script_runs_with_the_opt_in(monkeypatch) -> None:
    monkeypatch.setenv(_ENV, "1")
    module = _load_execute_python_script()

    with (
        patch("dcc_mcp_zbrush._version_probe.is_zbrush_available", return_value=True),
        patch("dcc_mcp_zbrush.api.import_zbc", return_value=MagicMock()),
    ):
        result = module.execute_python("result = 40 + 2")

    assert result["success"] is True
    assert result["context"]["result"] == "42"
