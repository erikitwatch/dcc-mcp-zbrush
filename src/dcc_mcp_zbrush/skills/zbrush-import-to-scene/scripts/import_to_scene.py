"""Import an OBJ asset into ZBrush using the asset_import contract."""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from dcc_mcp_core.asset_import import (
    AssetDescriptor,
    AssetFileVariant,
    AssetFormat,
    AssetImportValidationError,
    ImportToSceneResult,
    MaterialMode,
)
from dcc_mcp_core.skill import skill_entry

from dcc_mcp_zbrush._obj_preflight import (
    obj_preflight_error,
    obj_preflight_unverifiable_error,
    scan_obj_oversized_faces,
)
from dcc_mcp_zbrush._skill_host import run_quiet_ui, subtool_name_from_path
from dcc_mcp_zbrush.api import with_zbrush, zb_error, zb_success

_SUPPORTED_FORMATS = {AssetFormat.OBJ, AssetFormat.UNKNOWN}
_DUPLICATE_CONTROL = "Tool:SubTool:Duplicate"
_MAX_LOWER_RES_STEPS = 16
_DELETE_SUBTOOL_CONTROL = "Tool:SubTool:Delete"


def _is_supported_variant(variant: AssetFileVariant) -> bool:
    return variant.format in _SUPPORTED_FORMATS and os.path.splitext(variant.local_path)[1].lower() == ".obj"


def _pick_variant(variants: List[AssetFileVariant]) -> Optional[AssetFileVariant]:
    """Return the preferred variant, or the first supported one, or the first available."""
    for v in variants:
        if v.preferred and _is_supported_variant(v):
            return v
    for v in variants:
        if _is_supported_variant(v):
            return v
    return variants[0] if variants else None


def _active_mesh_is_empty(zbc: Any) -> bool:
    try:
        return int(zbc.query_mesh3d(0)[0]) == 0
    except Exception:
        return False


def _discard_duplicate(zbc: Any, subtool_count_before: int) -> bool:
    """Delete the subtool a failed import duplicated; True once the count is back."""
    try:
        if zbc.exists(_DELETE_SUBTOOL_CONTROL) and zbc.is_enabled(_DELETE_SUBTOOL_CONTROL):
            zbc.press(_DELETE_SUBTOOL_CONTROL)
        return int(zbc.get_subtool_count()) == subtool_count_before
    except Exception:
        return False


def _preflight_failure(file_path: str) -> Optional[Dict[str, Any]]:
    """Scan the OBJ before anything is sent to ZBrush.

    A face with more than four vertices makes ZBrush's OBJ importer raise a
    blocking Note. While it is open the main thread holds the GIL and the
    bridge cannot answer, so refuse before pressing Tool:Import. A missing file
    is left for the host to report.
    """
    abs_path = os.path.abspath(file_path)
    if not os.path.isfile(abs_path):
        return None
    preflight = scan_obj_oversized_faces(abs_path)
    if not preflight["ok"]:
        return obj_preflight_unverifiable_error(preflight)
    if preflight["oversized"]:
        return obj_preflight_error(preflight)
    return None


def _import(zbc: Any, file_path: str) -> Dict[str, Any]:
    abs_path = os.path.abspath(file_path)
    if not os.path.isfile(abs_path):
        return {
            "success": False,
            "message": f"File does not exist: {abs_path}",
            "error": "FILE_NOT_FOUND",
            "imported_nodes": [],
        }
    can_duplicate = zbc.exists(_DUPLICATE_CONTROL) and zbc.is_enabled(_DUPLICATE_CONTROL)
    if not can_duplicate and not _active_mesh_is_empty(zbc):
        return {
            "success": False,
            "message": (
                f"{_DUPLICATE_CONTROL} is unavailable and the active subtool has geometry; "
                "refusing to import over it"
            ),
            "error": "SUBTOOL_DUPLICATE_UNAVAILABLE",
            "imported_nodes": [],
        }
    subtool_count_before = int(zbc.get_subtool_count())
    failure: Optional[Dict[str, Any]] = None

    def import_obj() -> None:
        nonlocal failure
        if can_duplicate:
            zbc.press(_DUPLICATE_CONTROL)
            if int(zbc.get_subtool_count()) != subtool_count_before + 1:
                failure = {
                    "success": False,
                    "message": "ZBrush did not create an import target subtool",
                    "error": "SUBTOOL_CREATE_FAILED",
                    "imported_nodes": [],
                }
                return
        try:
            if can_duplicate:
                lowered = 0
                while zbc.exists("Tool:Geometry:Lower Res") and zbc.is_enabled("Tool:Geometry:Lower Res"):
                    if lowered >= _MAX_LOWER_RES_STEPS:
                        raise RuntimeError(f"Lower Res did not finish after {_MAX_LOWER_RES_STEPS} presses")
                    zbc.press("Tool:Geometry:Lower Res")
                    lowered += 1
                if zbc.exists("Tool:Geometry:Del Higher") and zbc.is_enabled("Tool:Geometry:Del Higher"):
                    zbc.press("Tool:Geometry:Del Higher")
            zbc.set_next_filename(abs_path)
            zbc.press("Tool:Import")
        except Exception as exc:
            if not can_duplicate:
                raise
            failure = {
                "success": False,
                "message": f"ZBrush could not import {abs_path}: {exc}",
                "error": "IMPORT_FAILED",
                "imported_nodes": [],
                "duplicate_removed": _discard_duplicate(zbc, subtool_count_before),
            }

    run_quiet_ui(zbc, import_obj)
    if failure is not None:
        return failure
    subtool_count_after = int(zbc.get_subtool_count())
    active_path = str(zbc.get_active_tool_path() or "")
    subtool_name = subtool_name_from_path(active_path)
    return {
        "success": True,
        "file_path": abs_path,
        "imported_nodes": [subtool_name] if subtool_name else [],
        "imported_subtool": {"index": int(zbc.get_active_subtool_index()), "name": subtool_name},
        "subtool_count_before": subtool_count_before,
        "subtool_count_after": subtool_count_after,
        "active_tool_path": active_path,
    }


@skill_entry
@with_zbrush
def import_to_scene(
    asset_id: str,
    variants: List[Dict[str, Any]],
    unit_hint: str = "unitless",
    up_axis: str = "y",
    material_mode: str = MaterialMode.AS_AUTHORED,
    **kwargs: Any,
) -> dict:
    from dcc_mcp_zbrush._skill_host import run_in_zbrush  # noqa: PLC0415

    # Build and validate descriptor from incoming payload
    try:
        descriptor = AssetDescriptor.from_dict(
            {
                "asset_id": asset_id,
                "variants": variants,
                "unit_hint": unit_hint,
                "up_axis": up_axis,
            }
        )
        descriptor.validate()
    except (AssetImportValidationError, KeyError, TypeError, ValueError) as exc:
        return zb_error(
            f"Invalid AssetDescriptor: {exc}",
            "INVALID_DESCRIPTOR",
            prompt="Provide asset_id and at least one variant with a local_path.",
        )

    variant = _pick_variant(list(descriptor.variants))
    if variant is None:
        return zb_error(
            "No usable variant found in AssetDescriptor",
            "NO_VARIANT",
            prompt="Add at least one variant with a non-empty local_path.",
        )

    if not _is_supported_variant(variant):
        return zb_error(
            "Only OBJ files can be imported without opening an interactive ZBrush dialog.",
            "UNSUPPORTED_FORMAT",
            prompt="Convert the asset to OBJ, then call import_to_scene again.",
        )

    warnings = []
    payload = _preflight_failure(variant.local_path) or run_in_zbrush(
        lambda zbc: _import(zbc, variant.local_path),
        "import_to_scene",
        allow_domain_failure=True,
        file_path=variant.local_path,
    )

    if not payload.get("success", True):
        result = ImportToSceneResult(
            success=False,
            imported_nodes=[],
            warnings=warnings,
            error_message=payload.get("message", "Import failed"),
            extra={key: payload[key] for key in ("preflight", "duplicate_removed") if key in payload},
        )
        return zb_error(
            result.error_message or "Import failed",
            payload.get("error", "IMPORT_FAILED"),
            prompt=(
                "Fix the reported faces, then call import_to_scene again."
                if payload.get("error") == "OBJ_FACE_TOO_LARGE"
                else "Check that the file path is correct and ZBrush is running."
            ),
            **result.to_dict(),
        )

    imported_nodes = payload.get("imported_nodes", [])
    result = ImportToSceneResult(
        success=True,
        imported_nodes=imported_nodes,
        warnings=warnings,
        extra={
            "asset_id": asset_id,
            "file_path": payload.get("file_path", variant.local_path),
            "active_tool_path": payload.get("active_tool_path", ""),
            "imported_subtool": payload.get("imported_subtool"),
            "subtool_count_before": payload.get("subtool_count_before"),
            "subtool_count_after": payload.get("subtool_count_after"),
        },
    )
    return zb_success(
        f"Imported '{asset_id}' → {imported_nodes}",
        prompt="Use zbrush_scene__list_subtools to confirm the new subtool.",
        **result.to_dict(),
    )


def main(**kwargs: Any) -> dict:
    return import_to_scene(**kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
