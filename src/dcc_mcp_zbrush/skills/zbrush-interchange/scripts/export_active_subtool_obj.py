"""Export the active subtool to OBJ using the ZBrush SDK export pattern."""

from __future__ import annotations

import os
import time

from dcc_mcp_core.skill import skill_entry

from dcc_mcp_zbrush._skill_host import run_quiet_ui, subtool_name_from_path
from dcc_mcp_zbrush.api import with_zbrush, zb_error, zb_success


def _failure(message: str, error: str, **context) -> dict:
    return {"success": False, "message": message, "error": error, **context}


def _export(zbc, output_path: str, overwrite: bool = False) -> dict:
    if not output_path or not os.path.isabs(output_path):
        return _failure("output_path must be an absolute path", "OUTPUT_PATH_NOT_ABSOLUTE", output_path=output_path)
    abs_path = os.path.abspath(output_path)
    if os.path.splitext(abs_path)[1].lower() != ".obj":
        return _failure("output_path must end in .obj", "UNSUPPORTED_FORMAT", output_path=abs_path)
    directory = os.path.dirname(abs_path)
    if not os.path.isdir(directory):
        return _failure(f"Output directory does not exist: {directory}", "OUTPUT_DIR_MISSING", output_path=abs_path)
    if os.path.exists(abs_path) and not overwrite:
        return _output_exists(abs_path)

    stem = os.path.splitext(os.path.basename(abs_path))[0]
    stage_path = os.path.join(directory, f".{stem}-{os.getpid()}-{time.time_ns()}.obj")

    def export_obj() -> None:
        zbc.set_next_filename(stage_path)
        zbc.press("Tool:Export")

    try:
        run_quiet_ui(zbc, export_obj)
        if not os.path.isfile(stage_path) or os.path.getsize(stage_path) == 0:
            return _failure("ZBrush did not export a non-empty OBJ file", "EXPORT_FAILED", output_path=abs_path)
        if os.path.exists(abs_path) and not overwrite:
            return _output_exists(abs_path)
        os.replace(stage_path, abs_path)
    finally:
        if os.path.isfile(stage_path):
            os.remove(stage_path)
    path = str(zbc.get_active_tool_path() or "")
    return {
        "output_path": abs_path,
        "bytes": os.path.getsize(abs_path),
        "active_tool_path": path,
        "subtool_name": subtool_name_from_path(path),
    }


def _output_exists(abs_path: str) -> dict:
    return _failure(
        f"Output already exists: {abs_path}. Pass overwrite=true to replace it.",
        "OUTPUT_EXISTS",
        output_path=abs_path,
    )


@skill_entry
@with_zbrush
def export_active_subtool_obj(output_path: str, overwrite: bool = False, **kwargs) -> dict:
    from dcc_mcp_zbrush._skill_host import run_in_zbrush  # noqa: PLC0415

    payload = run_in_zbrush(
        lambda zbc: _export(zbc, output_path, overwrite),
        "export_active_subtool_obj",
        allow_domain_failure=True,
        output_path=output_path,
        overwrite=overwrite,
    )
    if payload.get("success") is False:
        context = {key: value for key, value in payload.items() if key not in {"success", "message", "error"}}
        return zb_error(
            payload.get("message", "OBJ export failed"),
            payload.get("error", "EXPORT_FAILED"),
            prompt=(
                "Pass overwrite=true to replace the existing file."
                if payload.get("error") == "OUTPUT_EXISTS"
                else "Use an absolute .obj path in an existing directory."
            ),
            **context,
        )
    return zb_success(
        f"Exported active subtool to {payload['output_path']}",
        prompt="Import the OBJ in Maya, Blender, or your target DCC.",
        **payload,
    )


def main(**kwargs) -> dict:
    return export_active_subtool_obj(**kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
