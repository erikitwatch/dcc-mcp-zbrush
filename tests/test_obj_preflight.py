"""Tests for the OBJ face-size preflight (no live ZBrush required)."""

from __future__ import annotations

import builtins
import os

from tests.test_socket_bridge_plugin import _load_bridge_plugin

_REPORTER_PENTAGON = "v 0 1 0\nv 0.95 0.31 0\nv 0.59 -0.81 0\nv -0.59 -0.81 0\nv -0.95 0.31 0\nf 1 2 3 4 5\n"


def _scan(path, **kwargs):
    from dcc_mcp_zbrush._obj_preflight import scan_obj_oversized_faces

    return scan_obj_oversized_faces(str(path), **kwargs)


def test_reporter_pentagon_is_detected(tmp_path):
    """The exact repro from the issue: a single five-vertex face."""
    obj = tmp_path / "pentagon.obj"
    obj.write_text(_REPORTER_PENTAGON, encoding="utf-8")

    result = _scan(obj)

    assert result["ok"] is True
    assert result["faces_checked"] == 1
    assert result["oversized"] == [{"line": 6, "vertex_count": 5}]
    assert result["truncated"] is False


def test_quad_only_mesh_passes(tmp_path):
    obj = tmp_path / "quad.obj"
    obj.write_text("v 0 0 0\nv 1 0 0\nv 1 1 0\nv 0 1 0\nf 1 2 3 4\n", encoding="utf-8")

    result = _scan(obj)

    assert result["ok"] is True
    assert result["oversized"] == []
    assert result["truncated"] is False


def test_triangle_only_mesh_passes(tmp_path):
    obj = tmp_path / "tri.obj"
    obj.write_text("v 0 0 0\nv 1 0 0\nv 1 1 0\nf 1 2 3\n", encoding="utf-8")

    result = _scan(obj)

    assert result["ok"] is True
    assert result["oversized"] == []


def test_vertex_texture_normal_triplets_count_as_vertices(tmp_path):
    obj = tmp_path / "triplet.obj"
    obj.write_text("f 1/1/1 2/2/2 3/3/3 4/4/4 5/5/5\n", encoding="utf-8")

    assert _scan(obj)["oversized"] == [{"line": 1, "vertex_count": 5}]


def test_negative_indices_are_counted(tmp_path):
    obj = tmp_path / "negative.obj"
    obj.write_text("f -1 -2 -3 -4 -5\n", encoding="utf-8")

    assert _scan(obj)["oversized"] == [{"line": 1, "vertex_count": 5}]


def test_non_face_records_are_ignored(tmp_path):
    obj = tmp_path / "mixed.obj"
    obj.write_text(
        "# a comment\n"
        "\n"
        "v 0 0 0\n"
        "vt 0 0\n"
        "vn 0 0 1\n"
        "usemtl default\n"
        "f 1 2 3 4 5  # pentagon: this note must not be counted\n",
        encoding="utf-8",
    )

    result = _scan(obj)

    assert result["faces_checked"] == 1
    assert result["oversized"] == [{"line": 7, "vertex_count": 5}]


def test_crlf_line_endings_are_handled(tmp_path):
    obj = tmp_path / "crlf.obj"
    obj.write_bytes(_REPORTER_PENTAGON.replace("\n", "\r\n").encode("utf-8"))

    assert _scan(obj)["oversized"] == [{"line": 6, "vertex_count": 5}]


def test_utf8_bom_does_not_hide_a_leading_face(tmp_path):
    """A BOM would otherwise make the first `f` record unrecognisable."""
    obj = tmp_path / "bom.obj"
    obj.write_bytes(b"\xef\xbb\xbff 1 2 3 4 5\n")

    result = _scan(obj)

    assert result["ok"] is True
    assert result["oversized"] == [{"line": 1, "vertex_count": 5}]


def test_backslash_continuation_is_joined_before_counting(tmp_path):
    """OBJ allows a trailing backslash to continue a record onto the next line."""
    obj = tmp_path / "continued.obj"
    obj.write_text("f 1 2 3 \\\n4 5 6\n", encoding="utf-8")

    result = _scan(obj)

    assert result["faces_checked"] == 1
    assert result["oversized"] == [{"line": 1, "vertex_count": 6}]


def test_bare_face_record_is_counted(tmp_path):
    obj = tmp_path / "bare.obj"
    obj.write_text("f\nf 1 2 3 4 5\n", encoding="utf-8")

    result = _scan(obj)

    assert result["faces_checked"] == 2
    assert result["oversized"] == [{"line": 2, "vertex_count": 5}]


def test_report_is_truncated_at_max_faces(tmp_path):
    obj = tmp_path / "many.obj"
    obj.write_text("".join("f 1 2 3 4 5\n" for _ in range(12)), encoding="utf-8")

    result = _scan(obj)

    assert len(result["oversized"]) == 8
    assert result["truncated"] is True
    assert result["ok"] is True


def test_oversized_file_is_refused(tmp_path):
    obj = tmp_path / "huge.obj"
    obj.write_text("f 1 2 3 4\n", encoding="utf-8")

    result = _scan(obj, max_bytes=1)

    assert result["ok"] is False
    assert result["reason"] == "FILE_TOO_LARGE"


def test_missing_file_is_unreadable(tmp_path):
    result = _scan(tmp_path / "does-not-exist.obj")

    assert result["ok"] is False
    assert result["reason"] == "UNREADABLE"


def test_directory_path_is_unreadable(tmp_path):
    result = _scan(tmp_path)

    assert result["ok"] is False
    assert result["reason"] == "UNREADABLE"


def test_non_utf8_comment_and_mtllib_lines_do_not_fail_the_scan(tmp_path):
    obj = tmp_path / "legacy.obj"
    obj.write_bytes(b"# caf\xe9 export\nmtllib mat\xe9riau.mtl\nv 0 0 0\nf 1 2 3 4 5\n")

    result = _scan(obj)

    assert result["ok"] is True
    assert result["oversized"] == [{"line": 4, "vertex_count": 5}]


def test_non_utf8_bytes_inside_a_face_record_are_still_counted(tmp_path):
    obj = tmp_path / "binary.obj"
    obj.write_bytes(b"f 1 2 3 \xff\xfe 5\n")

    result = _scan(obj)

    assert result["ok"] is True
    assert result["oversized"] == [{"line": 1, "vertex_count": 5}]


def test_size_cap_defaults_to_1024_mb_and_is_configurable(monkeypatch):
    from dcc_mcp_zbrush import _env

    monkeypatch.delenv("DCC_MCP_ZBRUSH_OBJ_PREFLIGHT_MAX_MB", raising=False)
    assert _env.resolve_obj_preflight_max_bytes() == 1024 * 1024 * 1024
    monkeypatch.setenv("DCC_MCP_ZBRUSH_OBJ_PREFLIGHT_MAX_MB", "2")
    assert _env.resolve_obj_preflight_max_bytes() == 2 * 1024 * 1024
    for invalid in ("0", "-5", "lots"):
        monkeypatch.setenv("DCC_MCP_ZBRUSH_OBJ_PREFLIGHT_MAX_MB", invalid)
        assert _env.resolve_obj_preflight_max_bytes() == 1024 * 1024 * 1024


def test_scan_honours_the_configured_size_cap(tmp_path, monkeypatch):
    obj = tmp_path / "big.obj"
    obj.write_bytes(b"# padding\n" + b"v 0 0 0\n" * 200_000)
    assert obj.stat().st_size > 1024 * 1024

    monkeypatch.setenv("DCC_MCP_ZBRUSH_OBJ_PREFLIGHT_MAX_MB", "1")
    assert _scan(obj)["reason"] == "FILE_TOO_LARGE"
    monkeypatch.setenv("DCC_MCP_ZBRUSH_OBJ_PREFLIGHT_MAX_MB", "8")
    assert _scan(obj)["ok"] is True


class TestScanCache:
    def _counting_scan(self, monkeypatch):
        from dcc_mcp_zbrush import _obj_preflight

        calls = []
        original = _obj_preflight._scan

        def counting(path, max_faces, result):
            calls.append(path)
            return original(path, max_faces, result)

        monkeypatch.setattr(_obj_preflight, "_scan", counting)
        return calls

    def test_unchanged_file_is_scanned_once(self, tmp_path, monkeypatch):
        obj = tmp_path / "cached.obj"
        obj.write_text(_REPORTER_PENTAGON, encoding="utf-8")
        calls = self._counting_scan(monkeypatch)

        first = _scan(obj)
        second = _scan(obj)

        assert len(calls) == 1
        assert first == second

    def test_changed_size_or_mtime_invalidates_the_entry(self, tmp_path, monkeypatch):
        obj = tmp_path / "edited.obj"
        obj.write_text("f 1 2 3 4\n", encoding="utf-8")
        calls = self._counting_scan(monkeypatch)

        assert _scan(obj)["oversized"] == []
        obj.write_text("f 1 2 3 4 5\n", encoding="utf-8")
        assert _scan(obj)["oversized"] == [{"line": 1, "vertex_count": 5}]
        stat = obj.stat()
        os.utime(obj, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000))
        _scan(obj)

        assert len(calls) == 3

    def test_callers_cannot_mutate_a_cached_result(self, tmp_path, monkeypatch):
        obj = tmp_path / "mutated.obj"
        obj.write_text(_REPORTER_PENTAGON, encoding="utf-8")
        calls = self._counting_scan(monkeypatch)

        _scan(obj)["oversized"].clear()

        assert _scan(obj)["oversized"] == [{"line": 6, "vertex_count": 5}]
        assert len(calls) == 1

    def test_failures_are_not_cached(self, tmp_path, monkeypatch):
        obj = tmp_path / "late.obj"
        assert _scan(obj)["reason"] == "UNREADABLE"
        obj.write_text("f 1 2 3\n", encoding="utf-8")
        assert _scan(obj)["ok"] is True


class TestPluginSizeGuard:
    def test_plugin_does_not_scan_faces_on_the_main_thread(self):
        plugin = _load_bridge_plugin()

        assert not hasattr(plugin, "_scan_obj_oversized_faces")
        assert not hasattr(plugin, "_iter_obj_lines")

    def test_guard_passes_a_normal_file_without_reading_it(self, tmp_path, monkeypatch):
        plugin = _load_bridge_plugin()
        obj = tmp_path / "pentagon.obj"
        obj.write_text(_REPORTER_PENTAGON, encoding="utf-8")

        def fail(*_args, **_kwargs):
            raise AssertionError("the plugin must not read the OBJ")

        monkeypatch.setattr(builtins, "open", fail)

        assert plugin._obj_size_guard(str(obj)) is None

    def test_guard_refuses_a_file_over_the_configured_cap(self, tmp_path, monkeypatch):
        plugin = _load_bridge_plugin()
        obj = tmp_path / "big.obj"
        obj.write_bytes(b"v 0 0 0\n" * 200_000)
        monkeypatch.setenv("DCC_MCP_ZBRUSH_OBJ_PREFLIGHT_MAX_MB", "1")

        guard = plugin._obj_size_guard(str(obj))

        assert guard["reason"] == "FILE_TOO_LARGE"
        assert plugin._import_to_scene(str(obj))["error"] == "OBJ_PREFLIGHT_FAILED"

    def test_guard_default_cap_is_1024_mb(self, tmp_path, monkeypatch):
        plugin = _load_bridge_plugin()
        obj = tmp_path / "ok.obj"
        obj.write_bytes(b"v 0 0 0\n" * 200_000)
        monkeypatch.delenv("DCC_MCP_ZBRUSH_OBJ_PREFLIGHT_MAX_MB", raising=False)

        assert plugin._obj_size_guard(str(obj)) is None

    def test_guard_reports_a_missing_file(self, tmp_path):
        plugin = _load_bridge_plugin()

        assert plugin._obj_size_guard(str(tmp_path / "gone.obj"))["reason"] == "UNREADABLE"


class TestErrorPayloads:
    def test_preflight_error_names_the_offending_faces(self):
        from dcc_mcp_zbrush._obj_preflight import obj_preflight_error

        payload = obj_preflight_error(
            {
                "ok": True,
                "oversized": [{"line": 6, "vertex_count": 5}],
                "truncated": False,
            }
        )

        assert payload["success"] is False
        assert payload["error"] == "OBJ_FACE_TOO_LARGE"
        assert "1 face with more than 4 vertices" in payload["message"]
        assert payload["imported_nodes"] == []

    def test_preflight_error_pluralises_multiple_faces(self):
        from dcc_mcp_zbrush._obj_preflight import obj_preflight_error

        payload = obj_preflight_error({"ok": True, "oversized": [{"line": 1}, {"line": 2}]})

        assert "2 faces with more than 4 vertices" in payload["message"]

    def test_unverifiable_error_is_fail_closed(self):
        from dcc_mcp_zbrush._obj_preflight import obj_preflight_unverifiable_error

        payload = obj_preflight_unverifiable_error({"ok": False, "reason": "UNREADABLE"})

        assert payload["error"] == "OBJ_PREFLIGHT_FAILED"
        assert "UNREADABLE" in payload["message"]

