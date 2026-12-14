"""Environment variable resolvers."""

from __future__ import annotations


def test_refine_face_ceiling_environment(monkeypatch):
    from dcc_mcp_zbrush import _env

    monkeypatch.delenv("DCC_MCP_ZBRUSH_REFINE_MAX_FACES", raising=False)
    assert _env.resolve_refine_max_faces() == 20_000_000
    monkeypatch.setenv("DCC_MCP_ZBRUSH_REFINE_MAX_FACES", "5000000")
    assert _env.resolve_refine_max_faces() == 5_000_000
    for invalid in ("0", "-1", "many"):
        monkeypatch.setenv("DCC_MCP_ZBRUSH_REFINE_MAX_FACES", invalid)
        assert _env.resolve_refine_max_faces() == 20_000_000


def test_is_zbrush_available_is_cached_once_it_succeeds(monkeypatch):
    import sys
    import types

    from dcc_mcp_zbrush import _version_probe

    monkeypatch.setattr(_version_probe, "_zbrush_available", False)
    package = types.ModuleType("zbrush")
    package.__path__ = []
    monkeypatch.setitem(sys.modules, "zbrush", package)
    monkeypatch.setitem(sys.modules, "zbrush.commands", types.ModuleType("zbrush.commands"))
    assert _version_probe.is_zbrush_available() is True

    monkeypatch.delitem(sys.modules, "zbrush.commands")
    monkeypatch.delitem(sys.modules, "zbrush")
    assert _version_probe.is_zbrush_available() is True


def test_is_zbrush_available_does_not_cache_a_failure(monkeypatch):
    import sys

    from dcc_mcp_zbrush import _version_probe

    monkeypatch.setattr(_version_probe, "_zbrush_available", False)
    monkeypatch.delitem(sys.modules, "zbrush", raising=False)
    monkeypatch.delitem(sys.modules, "zbrush.commands", raising=False)

    assert _version_probe.is_zbrush_available() is False
    assert _version_probe.is_zbrush_available() is False
    assert _version_probe._zbrush_available is False
