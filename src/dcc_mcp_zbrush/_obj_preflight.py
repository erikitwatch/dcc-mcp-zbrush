"""OBJ face-size validation performed before invoking ``Tool:Import``.

ZBrush's OBJ importer triangulates on load, and a face with more than four
vertices makes it raise a blocking Note. While that Note is open the ZBrush
main thread sits in a native ``GetSystemInput`` loop holding the GIL, so the
sidecar socket bridge cannot answer or dismiss it. Validating up front keeps
the Note from ever opening.

The scan runs in the sidecar process before a request is sent, never on
ZBrush's main thread; the bridge plugin only guards the file's size.
"""

from __future__ import annotations

import copy
import os
import threading
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Tuple

from dcc_mcp_zbrush import _env

MAX_FACE_VERTICES = 4

DEFAULT_MAX_FACES = 8
_CACHE_LIMIT = 32
_CACHE: "OrderedDict[Tuple[str, int, int, int], Dict[str, Any]]" = OrderedDict()
_CACHE_LOCK = threading.Lock()

_FACE_PREFIX = "f"


def _face_vertex_count(tokens: List[str]) -> int:
    """Count vertices in a face record, ignoring ``v/vt/vn`` index triplets."""
    count = 0
    for token in tokens:
        if not token:
            continue
        count += 1
    return count


def _iter_obj_lines(stream):
    """Yield ``(line_number, content)`` with BOM, comments and continuations resolved.

    Two OBJ syntax details matter for correctness and both are easy to miss:

    * A UTF-8 BOM prefixes the first line, which would otherwise make ``f``
      unrecognisable and silently skip the very face record we must catch.
    * A trailing backslash continues a record onto the next line, so a face can
      legally be split. Counting per-line would under-count its vertices.
    """
    pending = ""
    pending_start = 0
    for line_number, raw_line in enumerate(stream, start=1):
        # Strip the BOM only on the first line; utf-8-sig would also work but
        # this keeps the reader tolerant of a BOM anywhere in the stream.
        line = raw_line.lstrip("\ufeff").rstrip("\n").rstrip("\r")
        if not pending:
            pending_start = line_number
        comment = line.find("#")
        if comment != -1:
            line = line[:comment]
        stripped = line.strip()
        if stripped.endswith("\\"):
            pending += stripped[:-1] + " "
            continue
        combined = pending + stripped
        pending = ""
        if combined:
            yield pending_start, combined
    if pending.strip():
        yield pending_start, pending.strip()


def scan_obj_oversized_faces(
    path: str,
    *,
    max_faces: int = DEFAULT_MAX_FACES,
    max_bytes: Optional[int] = None,
) -> Dict[str, Any]:
    """Scan an OBJ for faces with more than ``MAX_FACE_VERTICES`` vertices.

    Streams the file and stops early once ``max_faces`` offenders are found, so
    a hostile or pathological mesh cannot produce an unbounded report. Files
    larger than ``max_bytes`` (``DCC_MCP_ZBRUSH_OBJ_PREFLIGHT_MAX_MB``, 1024 MB
    by default) are refused. Text is decoded with ``errors="replace"``, so
    non-UTF-8 comments or ``mtllib`` names do not fail the scan. Results are
    cached by path, modification time and size.

    Returns a dict with ``ok``, ``faces_checked``, ``oversized`` (a list of
    ``{"line": int, "vertex_count": int}``), ``truncated``, ``size_bytes`` and
    an optional ``reason``. A caller must treat ``ok=False`` as "could not
    verify" and refuse the import: failing open would reintroduce the Note.
    """
    result: Dict[str, Any] = {
        "ok": False,
        "faces_checked": 0,
        "oversized": [],
        "truncated": False,
        "max_face_vertices": MAX_FACE_VERTICES,
        "size_bytes": None,
        "reason": None,
    }

    limit = _env.resolve_obj_preflight_max_bytes() if max_bytes is None else max_bytes
    abs_path = os.path.abspath(path)
    try:
        stat = os.stat(abs_path)
    except OSError:
        result["reason"] = "UNREADABLE"
        return result

    size_bytes = stat.st_size
    result["size_bytes"] = size_bytes
    if size_bytes > limit:
        result["reason"] = "FILE_TOO_LARGE"
        return result

    key = (abs_path, stat.st_mtime_ns, size_bytes, max_faces)
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached is not None:
            _CACHE.move_to_end(key)
            return copy.deepcopy(cached)

    scanned = _scan(abs_path, max_faces, result)
    if scanned["ok"]:
        with _CACHE_LOCK:
            _CACHE[key] = copy.deepcopy(scanned)
            while len(_CACHE) > _CACHE_LIMIT:
                _CACHE.popitem(last=False)
    return scanned


def _scan(path: str, max_faces: int, result: Dict[str, Any]) -> Dict[str, Any]:
    oversized: List[Dict[str, int]] = []
    faces_checked = 0
    truncated = False

    try:
        with open(path, "r", encoding="utf-8", errors="replace") as stream:
            for line_number, line in _iter_obj_lines(stream):
                tokens = line.split()
                if not tokens or tokens[0] != _FACE_PREFIX:
                    continue

                faces_checked += 1
                vertex_count = _face_vertex_count(tokens[1:])
                if vertex_count > MAX_FACE_VERTICES:
                    oversized.append({"line": line_number, "vertex_count": vertex_count})
                    if len(oversized) >= max_faces:
                        truncated = True
                        break
    except OSError:
        result["reason"] = "UNREADABLE"
        return result

    result["ok"] = True
    result["faces_checked"] = faces_checked
    result["oversized"] = oversized
    result["truncated"] = truncated
    return result


def obj_preflight_error(preflight: Dict[str, Any]) -> Dict[str, Any]:
    """Build the import error payload for an OBJ that failed face validation."""
    faces = preflight.get("oversized") or []
    count = len(faces)
    plural = "face" if count == 1 else "faces"
    return {
        "success": False,
        "message": (
            "OBJ has {count} {plural} with more than {limit} vertices; "
            "ZBrush would open a blocking Note. Triangulate or quadrangulate "
            "the mesh first (ZRemesher or an external DCC) and retry."
        ).format(count=count, plural=plural, limit=MAX_FACE_VERTICES),
        "error": "OBJ_FACE_TOO_LARGE",
        "imported_nodes": [],
        "preflight": preflight,
    }


def obj_preflight_unverifiable_error(preflight: Dict[str, Any]) -> Dict[str, Any]:
    """Build the import error payload for an OBJ that could not be validated."""
    reason = preflight.get("reason") or "UNREADABLE"
    return {
        "success": False,
        "message": (
            "OBJ could not be validated before import ({reason}); refusing to "
            "press Tool:Import because an unreadable or oversized mesh may "
            "open a blocking Note. Verify the file and retry."
        ).format(reason=reason),
        "error": "OBJ_PREFLIGHT_FAILED",
        "imported_nodes": [],
        "preflight": preflight,
    }
