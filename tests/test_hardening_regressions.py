"""Regression tests for bugs found during the full-repository code audit."""

from __future__ import annotations

import base64
import math
import xml.etree.ElementTree as ET
from pathlib import Path

import build123d as bd
import ezdxf
import numpy as np
import pytest
import trimesh

from agy_3d_builds import bed_packer, cad_adapter, exporters, fea_solver, importer
from agy_3d_builds.models import JointSpec, PhysicsJoint
from agy_3d_builds.server import StudioRuntime, _model_result
from agy_3d_builds.storage import ProjectStore


def test_joint_models_accept_gear_hinge_slider() -> None:
    for jtype in ("fixed", "revolute", "hinge", "prismatic", "slider", "gear", "ball", "free"):
        js = JointSpec(name=f"j_{jtype}", type=jtype, parent="a", child="b", ratio=-2.0, jointA="j1", jointB="j2")
        pj = PhysicsJoint(name=f"p_{jtype}", type=jtype, parent="a", child="b", ratio=-2.0, jointA="j1", jointB="j2")
        assert js.type == jtype
        assert pj.type == jtype
        assert js.ratio == -2.0


def test_dxf_import_keeps_outline_and_subtracts_circles(tmp_path: Path) -> None:
    dxf_path = tmp_path / "plate_with_holes.dxf"
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (100, 0), (100, 50), (0, 50)], close=True)
    msp.add_circle((25, 25), radius=6.0)
    msp.add_circle((75, 25), radius=6.0)
    doc.saveas(str(dxf_path))

    res = importer.import_cad_file(dxf_path, extrude_mm=4.0)
    assert len(res["partSpecs"]) == 1
    solid = res["partSpecs"][0].shape
    expected_vol = (100.0 * 50.0 - 2.0 * math.pi * 36.0) * 4.0
    assert abs(float(solid.volume) - expected_vol) / expected_vol < 0.01


def test_write_base64_blob_rejects_unsupported_extension(tmp_path: Path) -> None:
    out_dir = tmp_path / "blob_out"
    payload = base64.b64encode(b"malicious").decode("ascii")
    for bad in ("script.exe", "notes.txt", "archive.zip"):
        with pytest.raises(ValueError, match="Unsupported extension"):
            importer.write_base64_blob_to_file(bad, payload, out_dir)
    assert not out_dir.exists()


def test_sketch_dict_to_face_combines_lines_and_arcs() -> None:
    # Closed D-shape: vertical line from (0, -10) to (0, 10) + semicircle arc (radius 10, right half)
    sketch = {
        "name": "d_profile",
        "plane": "XY",
        "unit": "mm",
        "shapes": [
            {"type": "line", "points": [[0.0, 10.0], [0.0, -10.0]]},
            {"type": "arc", "cx": 0.0, "cy": 0.0, "r": 10.0, "startAngle": -90.0, "endAngle": 90.0, "ccw": True},
        ],
    }
    face = cad_adapter.sketch_dict_to_face(sketch)
    assert face is not None
    expected_area = 0.5 * math.pi * 100.0
    assert abs(float(face.area) - expected_area) / expected_area < 0.02


def test_fea_non_fdm_skips_z_layer_knockdown() -> None:
    mat = fea_solver.resolve_material("Aluminum-6061")
    E_xy, _, y_xy, _, _ = fea_solver._effective_material_props(mat, infill_percent=100.0, layer_direction="xy")
    E_z, _, y_z, _, _ = fea_solver._effective_material_props(mat, infill_percent=100.0, layer_direction="z")
    assert E_xy == E_z == mat["E"]
    assert y_xy == y_z == mat["yield"]

    pla = fea_solver.resolve_material("PLA")
    _, _, y_pla_xy, _, _ = fea_solver._effective_material_props(pla, infill_percent=100.0, layer_direction="xy")
    _, _, y_pla_z, _, _ = fea_solver._effective_material_props(pla, infill_percent=100.0, layer_direction="z")
    assert y_pla_z < y_pla_xy * 0.65


def test_cad_study_dict_passes_parse_study() -> None:
    from cad._internal.fea.study import parse_study

    faces = [
        {"ref": "part/face 1", "center_mm": [0.0, 10.0, 3.0], "normal": [-1.0, 0.0, 0.0], "area_mm2": 120.0},
        {"ref": "part/face 2", "center_mm": [100.0, 10.0, 3.0], "normal": [1.0, 0.0, 0.0], "area_mm2": 120.0},
    ]
    study_dict = fea_solver._build_cad_study_dict(
        mat_name="Aluminum-6061",
        E_eff=68900.0,
        nu=0.33,
        yield_eff=276.0,
        rho_eff_g_cm3=2.7,
        faces=faces,
        fixed_faces=[{"selector": "min_x"}],
        loads=[{"type": "force", "selector": "max_x", "vector_N": [0.0, 0.0, -50.0]}],
        bmin=np.array([0.0, 10.0, 3.0]),
        bmax=np.array([100.0, 10.0, 3.0]),
    )
    parsed = parse_study(study_dict)
    assert parsed.fixtures[0].faces == ("part/face 1",)
    assert parsed.loads[0].faces == ("part/face 2",)


def test_bed_packer_fits_full_bed_part_and_centers_symmetrically() -> None:
    # Voron v0.2 bed is 120x120x120 mm; a 120x40x10 mm part must fit and be centered at (0, 0).
    tm = trimesh.creation.box(extents=[120.0, 40.0, 10.0])
    parts_data = [{"id": "full_span", "name": "Full Span", "volumeMm3": float(tm.volume), "material": "PLA"}]
    layout = bed_packer.pack_print_bed(parts_data, {"full_span": tm}, printer_id="voron_v02", auto_orient=False, gap_mm=6.0)
    assert layout["fits"] is True
    pl = layout["placements"][0]
    bmin = pl["bboxMm"]["min"]
    bmax = pl["bboxMm"]["max"]
    assert abs((bmin[0] + bmax[0]) * 0.5) < 1e-2
    assert abs((bmin[1] + bmax[1]) * 0.5) < 1e-2
    assert bmin[0] >= -60.0 - 1e-2 and bmax[0] <= 60.0 + 1e-2


def test_template_svg_escapes_xml_and_pdf_tile_unclipped(tmp_path: Path) -> None:
    view = {
        "width": 185.0,
        "height": 100.0,
        "visible": [[(0.0, 0.0), (185.0, 0.0), (185.0, 100.0), (0.0, 100.0), (0.0, 0.0)]],
        "hidden": [],
    }
    svg_path = tmp_path / "esc.svg"
    exporters._write_template_svg(view, 'Bracket <A> & "B"', svg_path)
    root = ET.fromstring(svg_path.read_text(encoding="utf-8"))
    assert root.tag.endswith("svg")

    pdf_path = tmp_path / "tiled.pdf"
    # On A4 (210 mm wide - 24 mm margins = 186 mm tile_w), a 185 mm part should fit on 1 page cleanly.
    pages = exporters._write_tiled_template_pdf(view, "WidePlate", "A4", pdf_path)
    assert pages == 1
    assert pdf_path.stat().st_size > 500


def test_model_result_caps_total_payload_including_images() -> None:
    from PIL import Image
    import io

    # Create a large incompressible noisy PNG (> 1 MiB raw)
    rng = np.random.default_rng(7)
    arr = rng.integers(0, 255, size=(1000, 1000, 3), dtype=np.uint8)
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, format="PNG")
    noisy_png = buf.getvalue()
    assert len(noisy_png) > 1_000_000

    res = _model_result("ok", {"projectId": "p"}, images=[noisy_png])
    img_b64_total = sum(len(b.data) for b in res.content if getattr(b, "type", "") == "image")
    assert img_b64_total <= 950_000


def test_lazy_storage_and_sketch_param_merge(tmp_path: Path) -> None:
    ws = tmp_path / "empty_ws"
    data = tmp_path / "data"
    ws.mkdir()
    store = ProjectStore(workspace_dir=ws, data_dir=data)
    assert store.list_projects() == []
    assert not (ws / "3d-builds").exists()

    # Ensure portable import wrapper survives without hardcoded paths in model.py
    rt = StudioRuntime(plugin_root=Path(__file__).resolve().parent.parent, data_dir=data, workspace_dir=ws)
    step_src = tmp_path / "cube.step"
    with exporters.silence_occt_messenger():
        bd.export_step(bd.Box(10, 10, 10), str(step_src))
    imp = rt.import_file_into_project(step_src, project_id="portable-cube")
    code = rt.store.load_model_code("portable-cube")
    assert str(ws) not in code
    assert "PROJECT_DIR" in code
    rebuilt = rt._rebuild_from_disk("portable-cube", summary="portable rebuild")
    assert rebuilt["totalVolumeMm3"] == pytest.approx(imp["totalVolumeMm3"], rel=1e-3)
