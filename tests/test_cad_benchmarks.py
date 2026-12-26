"""CAD kernel, geometry, hinge sweep, version history, renderer, and importer tests."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import build123d as bd
import pytest
from PIL import Image

from conftest import make_butt_hinge_parts, make_manifold_block_code


def _cad_build(
    code: str,
    params: list[dict[str, Any]] | None = None,
    sketches: list[dict[str, Any]] | None = None,
):
    from agy_3d_builds.cad_adapter import execute_model_code

    return execute_model_code(code, params=params, sketches=sketches)


def test_manifold_block_geometry_and_volume() -> None:
    """Manifold block with cross bores & mounting holes at origin matches analytical bbox & volume."""
    code, expected_vol = make_manifold_block_code(60.0, 40.0, 30.0, 12.0, 8.0, 5.0)
    params = [
        {"name": "length", "value": 60.0},
        {"name": "width", "value": 40.0},
        {"name": "height", "value": 30.0},
    ]
    res = _cad_build(code, params=params)

    assert len(res.parts_data) == 1
    p = res.parts_data[0]
    assert res.metrics["validSolids"] is True
    assert p["bbox"]["min"] == pytest.approx([0.0, 0.0, 0.0], abs=0.01)
    assert p["bbox"]["max"] == pytest.approx([60.0, 40.0, 30.0], abs=0.01)

    rel_err = abs(p["volumeMm3"] - expected_vol) / expected_vol
    assert rel_err <= 1e-4, f"Volume {p['volumeMm3']:.4f} vs analytical {expected_vol:.4f} (rel err {rel_err:.6f})"


def test_shelled_enclosure_min_wall() -> None:
    """Shelled enclosure produces a valid solid passing min-wall check."""
    code = """
import build123d as bd

W = float(PARAMS.get("width", 80.0))
D = float(PARAMS.get("depth", 50.0))
H = float(PARAMS.get("height", 30.0))
T = float(PARAMS.get("wall", 2.5))

with bd.BuildPart() as bp:
    with bd.Locations((W / 2.0, D / 2.0, H / 2.0)):
        bd.Box(W, D, H)
    top_face = bp.faces().sort_by(bd.Axis.Z)[-1]
    bd.offset(amount=-T, openings=top_face)

result = BuildOutput(
    parts=[PartSpec(id="enclosure", name="Enclosure", shape=bp.part, color="#10b981", material="PETG")]
)
"""
    res = _cad_build(code)
    assert len(res.parts_data) == 1
    assert res.metrics["validSolids"] is True
    min_wall = res.metrics["minWallMm"]
    assert min_wall is not None and min_wall >= 1.5, f"Expected minWallMm >= 1.5, got {min_wall}"


def test_butt_hinge_three_bodies_and_swept_clearance() -> None:
    """3-body butt hinge has 3 distinct valid solids and zero collision across 0..180 deg (15 deg steps)."""
    from agy_3d_builds.cad_adapter import check_pair_interference, check_swept_interference

    leaf_a, leaf_b, pin = make_butt_hinge_parts()
    for name, shp in [("leaf_a", leaf_a), ("leaf_b", leaf_b), ("pin", pin)]:
        assert shp.is_valid, f"{name} is not a valid B-Rep solid"
        assert len(shp.solids()) == 1, f"{name} should be 1 solid, got {len(shp.solids())}"
        assert shp.volume > 100.0

    # Check static 0 deg using cad_adapter's interference checker
    assert check_pair_interference(leaf_a, leaf_b) <= 1e-3
    assert check_pair_interference(leaf_a, pin) <= 1e-3
    assert check_pair_interference(leaf_b, pin) <= 1e-3

    # Check swept 0..180 deg in 15 deg steps via cad_adapter's swept checker
    shapes_map = {"leaf_a": leaf_a, "leaf_b": leaf_b, "pin": pin}
    hits = check_swept_interference(
        shapes_map=shapes_map,
        moving_part_id="leaf_b",
        static_part_ids=["leaf_a", "pin"],
        axis_origin=(0.0, 0.0, 0.0),
        axis_dir=(0.0, 0.0, 1.0),
        angles_deg=[float(a) for a in range(0, 181, 15)],
        min_volume_mm3=1e-3,
    )
    assert hits == [], f"Swept interference hits: {hits}"


def test_swept_bent_tube_step_round_trip(tmp_path: Path) -> None:
    """Swept bent tube builds as a valid solid and round-trips cleanly through STEP."""
    with bd.BuildPart() as bp:
        with bd.BuildLine():
            bd.Line((0, 0, 0), (0, 0, 30))
            bd.ThreePointArc((0, 0, 30), (5.858, 0, 44.142), (20, 0, 50))
            bd.Line((20, 0, 50), (50, 0, 50))
        with bd.BuildSketch(bd.Plane.XY):
            bd.Circle(6.0)
            bd.Circle(4.0, mode=bd.Mode.SUBTRACT)
        bd.sweep()

    tube = bp.part
    assert tube.is_valid
    assert len(tube.solids()) == 1
    orig_vol = float(tube.volume)
    assert orig_vol > 1000.0

    step_path = tmp_path / "bent_tube.step"
    bd.export_step(tube, str(step_path))
    reloaded = bd.import_step(str(step_path))
    assert reloaded.is_valid
    assert len(reloaded.solids()) == 1
    assert abs(float(reloaded.volume) - orig_vol) / orig_vol < 1e-4


def test_version_history_edit_restore_and_stale_flag(tmp_workspace_dir: Path, tmp_data_dir: Path) -> None:
    """Build v1 -> edit_params v2 -> restore v1 matches exact volume & params and marks buildPlan.stale."""
    from agy_3d_builds.storage import ProjectStore

    store = ProjectStore(workspace_dir=tmp_workspace_dir, data_dir=tmp_data_dir)
    pid = "ver-test"
    store.ensure_project(pid, name="Version Test")

    code_v1, vol_v1 = make_manifold_block_code(60.0, 40.0, 30.0, 12.0, 8.0, 5.0)
    params_v1 = [
        {"name": "length", "label": "Length", "value": 60.0, "min": 40.0, "max": 120.0, "step": 1.0, "unit": "mm"},
        {"name": "width", "label": "Width", "value": 40.0, "min": 30.0, "max": 80.0, "step": 1.0, "unit": "mm"},
        {"name": "height", "label": "Height", "value": 30.0, "min": 20.0, "max": 60.0, "step": 1.0, "unit": "mm"},
    ]

    build_v1 = _cad_build(code_v1, params=params_v1)
    actual_vol_v1 = build_v1.parts_data[0]["volumeMm3"]
    assert abs(actual_vol_v1 - vol_v1) / vol_v1 < 1e-4

    store.save_model_code(pid, code_v1)
    store.save_params(pid, params_v1, mark_stale=False)
    v1_num = store.create_version(pid, summary="Initial manifold v1", volume_mm3=actual_vol_v1, metrics=build_v1.metrics)

    store.save_build_plan(
        pid,
        {
            "mode": "3d_print",
            "stale": False,
            "bom": [],
            "cutList": [],
            "steps": [{"step": 1, "title": "Print", "description": "Print block", "highlightPartIds": ["manifold_block"]}],
            "templates": [],
        },
    )
    assert store.load_build_plan(pid)["stale"] is False

    # Edit params -> v2
    params_v2 = [dict(p, value=80.0 if p["name"] == "length" else p["value"]) for p in params_v1]
    _, vol_v2 = make_manifold_block_code(80.0, 40.0, 30.0, 12.0, 8.0, 5.0)
    build_v2 = _cad_build(code_v1, params=params_v2)
    actual_vol_v2 = build_v2.parts_data[0]["volumeMm3"]
    assert abs(actual_vol_v2 - vol_v2) / vol_v2 < 1e-4

    store.save_params(pid, params_v2, mark_stale=True)
    store.create_version(pid, summary="Extended length to 80mm", volume_mm3=actual_vol_v2, metrics=build_v2.metrics)
    assert store.load_build_plan(pid)["stale"] is True

    # Restore v1
    restored = store.restore_version(pid, v1_num)
    restored_map = {p["name"]: p["value"] for p in restored["params"]}
    assert restored_map["length"] == pytest.approx(60.0)
    rebuilt_v1 = _cad_build(restored["code"], params=restored["params"])
    assert abs(rebuilt_v1.parts_data[0]["volumeMm3"] - vol_v1) / vol_v1 < 1e-4


def test_four_view_headless_renderer() -> None:
    """Headless NumPy+Pillow renderer produces a valid non-empty 4-view PNG < 250 KB."""
    from agy_3d_builds.renderer import render_4view_sheet

    code, _ = make_manifold_block_code()
    res = _cad_build(code)
    png_bytes = render_4view_sheet(res.parts_data)

    assert png_bytes[:8] == b"\x89PNG\r\n\x1a\n", "Output must be a valid PNG"
    assert 1024 < len(png_bytes) < 250 * 1024, f"PNG size out of bounds: {len(png_bytes)} bytes"

    img = Image.open(io.BytesIO(png_bytes))
    assert img.width == 1280 and img.height == 960


@pytest.mark.parametrize("ext", [".step", ".stl", ".3mf", ".obj", ".dxf", ".svg"])
def test_importer_round_trip(tmp_path: Path, ext: str) -> None:
    """Importer accepts .step, .stl, .3mf, .obj, .dxf, and .svg files cleanly."""
    import ezdxf
    import trimesh
    from agy_3d_builds.exporters import export_3mf
    from agy_3d_builds.importer import import_cad_file

    sample_file = tmp_path / f"sample{ext}"
    if ext == ".step":
        with bd.BuildPart() as bp:
            bd.Box(20, 15, 10)
        bd.export_step(bp.part, str(sample_file))
    elif ext in (".stl", ".obj"):
        mesh = trimesh.creation.box(extents=[20.0, 15.0, 10.0])
        mesh.export(str(sample_file))
    elif ext == ".3mf":
        mesh = trimesh.creation.box(extents=[20.0, 15.0, 10.0])
        export_3mf([{"id": "box", "name": "box", "color": "#3b82f6", "mesh": mesh}], None, sample_file)
    elif ext == ".dxf":
        doc = ezdxf.new("R2010")
        msp = doc.modelspace()
        msp.add_lwpolyline([(0, 0), (30, 0), (30, 20), (0, 20), (0, 0)], close=True)
        doc.saveas(str(sample_file))
    elif ext == ".svg":
        sample_file.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="30mm" height="20mm" viewBox="0 0 30 20">'
            '<rect x="2" y="2" width="26" height="16" fill="none" stroke="black"/>'
            "</svg>",
            encoding="utf-8",
        )

    out = import_cad_file(sample_file)
    assert out is not None
    assert (len(out["partSpecs"]) + len(out["partsData"])) >= 1, f"No geometry imported for {ext}: {out}"
    assert out["extension"] == ext
