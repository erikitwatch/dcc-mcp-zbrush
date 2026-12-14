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
