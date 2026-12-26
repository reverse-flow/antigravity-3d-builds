"""Exporters, 2D DXF/PDF drawing, print bed packer, DIY template, and standalone HTML tests."""

from __future__ import annotations

import json
import re
import struct
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import build123d as bd
import ezdxf
import pytest
import trimesh


def _make_box_part(part_id: str, size: tuple[float, float, float], pos: tuple[float, float, float], color: str):
    with bd.BuildPart() as bp:
        with bd.Locations(pos):
            bd.Box(*size)
    shape = bp.part
    mesh = trimesh.creation.box(extents=list(size))
    mesh.apply_translation(list(pos))
    return shape, {
        "id": part_id,
        "name": part_id,
        "color": color,
        "material": "PLA",
        "mesh": mesh,
        "bbox": {
            "min": [pos[i] - size[i] / 2.0 for i in range(3)],
            "max": [pos[i] + size[i] / 2.0 for i in range(3)],
            "size": list(size),
        },
        "volumeMm3": float(mesh.volume),
        "massG": float(mesh.volume * 0.00124),
        "com": list(pos),
    }


def test_clean_step_export_excludes_deleted_part(tmp_path: Path) -> None:
    """Create 2 parts, delete 1, re-export STEP -> OCCT re-import sees ONLY 1 active solid."""
    from agy_3d_builds.exporters import export_step

    shape_a, _ = _make_box_part("part_a", (20, 20, 10), (10, 10, 5), "#3b82f6")
    shape_b, _ = _make_box_part("part_b", (15, 15, 15), (45, 10, 7.5), "#ef4444")

    step_two = tmp_path / "two_parts.step"
    export_step([("part_a", shape_a), ("part_b", shape_b)], step_two)
    reloaded_two = bd.import_step(str(step_two))
    assert len(reloaded_two.solids()) == 2

    # Now "delete" part_b and export only active part_a
    step_one = tmp_path / "one_part.step"
    export_step([("part_a", shape_a)], step_one)
    reloaded_one = bd.import_step(str(step_one))
    assert len(reloaded_one.solids()) == 1, f"Expected 1 solid after deletion, got {len(reloaded_one.solids())}"
    assert abs(float(reloaded_one.volume) - (20 * 20 * 10)) < 1.0


def test_export_3mf_opc_structure_colors_and_transforms(tmp_path: Path) -> None:
    """3MF export is a valid OPC ZIP with basematerials hex colors and non-overlapping transforms."""
    from agy_3d_builds.bed_packer import pack_print_bed
    from agy_3d_builds.exporters import export_3mf

    _, pa = _make_box_part("p1", (25, 25, 10), (12.5, 12.5, 5), "#2563eb")
    _, pb = _make_box_part("p2", (20, 30, 12), (50.0, 15.0, 6), "#16a34a")
    parts = [pa, pb]
    meshes = {p["id"]: p["mesh"] for p in parts}

    bed = pack_print_bed(parts, meshes, printer_id="bambu_a1", auto_orient=True, gap_mm=6.0)
    out_3mf = tmp_path / "assembly.3mf"
    export_3mf(parts, bed, out_3mf)

    assert out_3mf.exists() and out_3mf.stat().st_size > 200
    with zipfile.ZipFile(out_3mf, "r") as zf:
        names = set(zf.namelist())
        assert "[Content_Types].xml" in names
        assert "_rels/.rels" in names
        assert "3D/3dmodel.model" in names
        model_xml = zf.read("3D/3dmodel.model").decode("utf-8")

    root = ET.fromstring(model_xml)
    # Check basematerials colors (with or without namespace)
    bases = [el for el in root.iter() if el.tag.endswith("base")]
    assert len(bases) >= 2
    colors = [b.attrib.get("displaycolor", "").upper() for b in bases]
    assert any(c.startswith("#2563EB") for c in colors)
    assert any(c.startswith("#16A34A") for c in colors)

    items = [el for el in root.iter() if el.tag.endswith("item")]
    assert len(items) == 2
    transforms = [it.attrib.get("transform", "") for it in items]
    assert all(len(t.split()) == 12 for t in transforms), f"Missing 3x4 transform matrices: {transforms}"
    assert transforms[0] != transforms[1], "Parts should have distinct bed transforms"


def test_export_stl_binary_watertight(tmp_path: Path) -> None:
    """STL export writes a valid binary watertight mesh."""
    from agy_3d_builds.exporters import export_stl

    _, pa = _make_box_part("p1", (30, 20, 15), (15, 10, 7.5), "#888888")
    out_stl = tmp_path / "part.stl"
    export_stl([pa["mesh"]], out_stl)

    raw = out_stl.read_bytes()
    assert len(raw) >= 84
    tri_count = struct.unpack("<I", raw[80:84])[0]
    assert tri_count > 0
    assert len(raw) == 84 + 50 * tri_count

    loaded = trimesh.load(str(out_stl))
    assert loaded.is_watertight


def test_export_glb_magic_header(tmp_path: Path) -> None:
    """GLB export begins with valid glTF 2.0 binary magic header."""
    from agy_3d_builds.exporters import export_glb

    _, pa = _make_box_part("p1", (20, 20, 20), (10, 10, 10), "#f59e0b")
    out_glb = tmp_path / "part.glb"
    export_glb([pa], out_glb)

    raw = out_glb.read_bytes()
    assert len(raw) > 20
    magic, version, length = struct.unpack("<4sII", raw[:12])
    assert magic == b"glTF"
    assert version == 2
    assert length == len(raw)


def test_generate_drawing_pdf_and_dxf_audit(tmp_path: Path) -> None:
    """2D drawing emits vector PDF (%PDF-) and audited 1:1 DXF with $INSUNITS==4, layers & DIMENSIONs."""
    from agy_3d_builds.exporters import generate_drawing

    with bd.BuildPart() as bp:
        with bd.Locations((30.0, 20.0, 10.0)):
            bd.Box(60.0, 40.0, 20.0)
        with bd.Locations((30.0, 20.0, 10.0)):
            bd.Cylinder(radius=6.0, height=25.0, mode=bd.Mode.SUBTRACT)

    out = generate_drawing(
        bp.part,
        part_name="test_block",
        out_dir=tmp_path,
        sheet_size="A3",
        formats=["pdf", "dxf"],
        title="Test Block Drawing",
        material="Aluminum-6061",
    )

    pdf_path = Path(out.get("pdfPath") or out.get("pdf"))
    dxf_path = Path(out.get("dxfPath") or out.get("dxf"))
    assert pdf_path.exists()
    assert pdf_path.read_bytes()[:5] == b"%PDF-"
    assert pdf_path.stat().st_size > 1000

    assert dxf_path.exists()
    doc = ezdxf.readfile(str(dxf_path))
    auditor = doc.audit()
    assert len(auditor.errors) == 0, f"DXF audit errors: {auditor.errors}"
    assert doc.header.get("$INSUNITS") == 4, f"Expected $INSUNITS=4 (mm), got {doc.header.get('$INSUNITS')}"

    layer_names = {layer.dxf.name.upper() for layer in doc.layers}
    for required in ("OUTLINE", "HIDDEN", "CENTER", "DIMENSIONS"):
        assert required in layer_names, f"Missing DXF layer {required}; got {layer_names}"

    dims = list(doc.modelspace().query("DIMENSION"))
    assert len(dims) >= 2, f"Expected real DIMENSION entities, got {len(dims)}"
    # Verify at least one dimension matches true geometry (60, 40, or 20 mm)
    measurements = []
    for d in dims:
        try:
            measurements.append(abs(float(d.get_measurement())))
        except Exception:
            pass
    assert any(
        any(abs(m - target) <= 0.5 for target in (60.0, 40.0, 20.0)) for m in measurements
    ), f"No DIMENSION matched geometry (60/40/20 mm); got {measurements}"


def test_print_bed_packer_presets_overlap_and_overflow() -> None:
    """28+ printers, auto-orient z=0, non-overlapping placements, and overflow detection on tiny bed."""
    from agy_3d_builds.bed_packer import list_printers, pack_print_bed

    printers = list_printers()
    assert len(printers) >= 28, f"Expected >= 28 printer presets, got {len(printers)}"

    _, p1 = _make_box_part("p1", (40, 30, 20), (0, 0, 50), "#3b82f6")
    _, p2 = _make_box_part("p2", (35, 25, 15), (0, 0, 50), "#10b981")
    parts = [p1, p2]
    meshes = {p["id"]: p["mesh"] for p in parts}

    layout = pack_print_bed(parts, meshes, printer_id="bambu_a1", auto_orient=True, gap_mm=6.0)
    assert layout["fits"] is True
    assert len(layout["placements"]) == 2
    assert layout["estimatedFilamentG"] > 0
    assert layout["estimatedMinutes"] > 0

    # Check z=0 seating after applying rigid transform (rotationDeg + translation position)
    import numpy as np

    aabbs = []
    for pl in layout["placements"]:
        tm = meshes[pl["partId"]]
        rx, ry, rz = [np.deg2rad(float(v)) for v in pl["rotationDeg"]]
        Rx = np.array([[1, 0, 0], [0, np.cos(rx), -np.sin(rx)], [0, np.sin(rx), np.cos(rx)]])
        Ry = np.array([[np.cos(ry), 0, np.sin(ry)], [0, 1, 0], [-np.sin(ry), 0, np.cos(ry)]])
        Rz = np.array([[np.cos(rz), -np.sin(rz), 0], [np.sin(rz), np.cos(rz), 0], [0, 0, 1]])
        verts = (Rz @ Ry @ Rx @ tm.vertices.T).T + np.array(pl["position"], dtype=float)
        vmin, vmax = verts.min(axis=0), verts.max(axis=0)
        assert abs(float(vmin[2])) <= 0.5, f"Expected z~=0 seating after transform, got z_min={vmin[2]}"
        if "bboxMm" in pl:
            assert abs(float(pl["bboxMm"]["min"][2])) <= 0.5
        aabbs.append((vmin, vmax))

    # Check non-overlapping XY footprints
    (a_min, a_max), (b_min, b_max) = aabbs
    separated = (
        a_max[0] <= b_min[0] + 1e-3
        or b_max[0] <= a_min[0] + 1e-3
        or a_max[1] <= b_min[1] + 1e-3
        or b_max[1] <= a_min[1] + 1e-3
    )
    assert separated, f"Placements overlap in XY: {aabbs}"

    # Overflow detection on tiny printer (voron_v02 is 120x120x120)
    _, huge = _make_box_part("huge", (200, 200, 50), (0, 0, 0), "#ef4444")
    overflow = pack_print_bed([huge], {"huge": huge["mesh"]}, printer_id="voron_v02", auto_orient=True)
    assert overflow["fits"] is False


def test_generate_diy_templates(tmp_path: Path) -> None:
    """DIY templates generate valid 1:1 SVG and tiled PDF files."""
    from agy_3d_builds.exporters import generate_diy_templates

    shape_a, _ = _make_box_part("side_panel", (180, 120, 12), (90, 60, 6), "#a16207")
    templates = generate_diy_templates([("side_panel", shape_a)], tmp_path, paper_size="A4")
    assert len(templates) >= 1
    tpl = templates[0]
    svg_path = Path(tpl["svgPath"])
    pdf_path = Path(tpl["pdfPath"])
    assert svg_path.exists() and "<svg" in svg_path.read_text(encoding="utf-8")
    assert pdf_path.exists() and pdf_path.read_bytes()[:5] == b"%PDF-"


def test_standalone_html_builder_and_security(tmp_path: Path) -> None:
    """Standalone HTML < 5 MiB, zero external CDN tags, parses window.__STANDALONE_BUILD__ safely."""
    from agy_3d_builds.standalone_html import build_standalone_html

    fake_studio = tmp_path / "studio.html"
    fake_studio.write_text(
        "<!doctype html><html><head><meta charset='utf-8'><title>Studio</title></head>"
        "<body><div id='app'></div><script>console.log('ok');</script></body></html>",
        encoding="utf-8",
    )
    state = {
        "projects": [{"id": "p1", "name": "Test </script><!-- escape", "version": 1, "updatedAt": "2026-01-01"}],
        "activeProject": {"id": "p1", "name": "Test </script><!-- escape", "version": 1, "parts": []},
    }
    out_html = tmp_path / "standalone.html"
    build_standalone_html(fake_studio, state, out_html)

    raw = out_html.read_text(encoding="utf-8")
    assert out_html.stat().st_size < 5 * 1024 * 1024
    # No unallowlisted external script/link tags
    assert not re.search(r'<script[^>]+src=["\']https?://', raw, re.I)
    assert not re.search(r'<link[^>]+href=["\']https?://', raw, re.I)

    m = re.search(r"window\.__STANDALONE_BUILD__\s*=\s*(\{.*?\});\s*</script>", raw, re.S)
    assert m is not None, "Could not locate window.__STANDALONE_BUILD__ JSON script"
    parsed = json.loads(m.group(1))
    assert parsed["activeProject"]["name"] == "Test </script><!-- escape"
