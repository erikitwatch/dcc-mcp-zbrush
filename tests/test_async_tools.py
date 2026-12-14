"""Long-running tools run as core async jobs so remote clients can poll them."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

_SKILLS_ROOT = Path(__file__).parent.parent / "src" / "dcc_mcp_zbrush" / "skills"
_ASYNC_TOOLS = (
    ("zbrush-subtool", "remesh_active_subtool"),
    ("zbrush-subtool", "bake_active_subtool_map"),
    ("zbrush-viewport", "capture_turntable"),
)


def _tool(skill: str, name: str) -> dict:
    data = yaml.safe_load((_SKILLS_ROOT / skill / "tools.yaml").read_text(encoding="utf-8"))
    return next(tool for tool in data["tools"] if tool["name"] == name)


@pytest.mark.parametrize("skill, name", _ASYNC_TOOLS)
def test_long_running_tool_is_an_async_main_thread_job(skill: str, name: str) -> None:
    tool = _tool(skill, name)

    assert tool["execution"] == "async"
    assert tool["affinity"] == "main"
    assert tool["enforce_thread_affinity"] is True
    assert tool["timeout_hint_secs"] >= 600
    assert "jobs_get_status" in tool["description"]


def test_every_other_tool_stays_synchronous() -> None:
    async_names = {name for _skill, name in _ASYNC_TOOLS}
    for tools_yaml in _SKILLS_ROOT.glob("*/tools.yaml"):
        for tool in yaml.safe_load(tools_yaml.read_text(encoding="utf-8"))["tools"]:
            if tool["name"] not in async_names:
                assert tool["execution"] == "sync", tool["name"]


def test_skills_index_explains_how_to_poll_async_tools() -> None:
    text = (_SKILLS_ROOT / "SKILLS_INDEX.md").read_text(encoding="utf-8")

    assert "jobs_get_status" in text
    for _skill, name in _ASYNC_TOOLS:
        assert name in text
