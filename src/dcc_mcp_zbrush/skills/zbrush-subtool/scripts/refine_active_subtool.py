"""Apply a bounded subdivision and deformation pass to the active subtool."""

from __future__ import annotations

from dcc_mcp_core.skill import skill_entry

from dcc_mcp_zbrush import _env
from dcc_mcp_zbrush._skill_host import subtool_name_from_path
from dcc_mcp_zbrush.api import with_zbrush, zb_error, zb_success


def _refine(
    zbc,
    subdivision_levels: int,
    polish: float,
    inflate: float,
) -> dict:
    ceiling = _env.resolve_refine_max_faces()
    face_count = int(zbc.query_mesh3d(1)[0])
    projected = face_count * 4 ** max(0, subdivision_levels)
    if projected > ceiling:
        return {
            "success": False,
            "message": (
                f"Refining {face_count} faces by {subdivision_levels} level(s) would reach {projected} faces, "
                f"over the {ceiling} face ceiling ({_env.ENV_REFINE_MAX_FACES})"
            ),
            "error": "REFINE_TOO_LARGE",
            "face_count": face_count,
            "projected_face_count": projected,
            "max_face_count": ceiling,
        }
    deformations = {}
    if polish:
        deformations["Tool:Deformation:Polish"] = float(polish)
    if inflate:
        deformations["Tool:Deformation:Inflate"] = float(inflate)
    originals = {item_path: zbc.get(item_path) for item_path in deformations}
    try:
        for _ in range(subdivision_levels):
            zbc.press("Tool:Geometry:Divide")
        for item_path, value in deformations.items():
            zbc.set(item_path, value)
    finally:
        for item_path, value in originals.items():
            zbc.set(item_path, value)
    path = str(zbc.get_active_tool_path() or "")
    return {
        "active_tool_path": path,
        "subtool_name": subtool_name_from_path(path),
        "subdivision_levels": subdivision_levels,
        "polish": float(polish),
        "inflate": float(inflate),
        "face_count_before": face_count,
        "projected_face_count": projected,
    }


@skill_entry
@with_zbrush
def refine_active_subtool(
    subdivision_levels: int = 1,
    polish: float = 0,
    inflate: float = 0,
    **kwargs,
) -> dict:
    from dcc_mcp_zbrush._skill_host import run_in_zbrush  # noqa: PLC0415

    payload = run_in_zbrush(
        lambda zbc: _refine(zbc, subdivision_levels, polish, inflate),
        "refine_active_subtool",
        allow_domain_failure=True,
        subdivision_levels=subdivision_levels,
        polish=polish,
        inflate=inflate,
    )
    if payload.get("success") is False:
        context = {key: value for key, value in payload.items() if key not in {"success", "message", "error"}}
        return zb_error(
            payload.get("message", "Refine failed"),
            payload.get("error", "REFINE_FAILED"),
            prompt="Lower subdivision_levels or raise the ceiling with DCC_MCP_ZBRUSH_REFINE_MAX_FACES.",
            **context,
        )
    return zb_success(
        f"Refined active subtool with {subdivision_levels} subdivision level(s)",
        prompt="Export the active subtool or inspect it before further sculpting.",
        **payload,
    )


def main(**kwargs) -> dict:
    return refine_active_subtool(**kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
