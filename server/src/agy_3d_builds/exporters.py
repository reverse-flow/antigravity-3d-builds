"""Exporters for STEP, STL, 3MF, GLB, HLR 2D engineering drawings (PDF/DXF), and DIY templates."""

from __future__ import annotations

import math
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

import ezdxf
import numpy as np
import trimesh
from reportlab.lib import colors as rl_colors
from reportlab.lib.pagesizes import A3, A4, LETTER, landscape
from reportlab.lib.units import mm as rl_mm
from reportlab.pdfgen import canvas as rl_canvas


def _unwrap_topo_shape(shape: Any) -> Any:
    """Extract an OCP TopoDS_Shape from build123d Shape/Part/Compound or raw OCP shape."""
    if shape is None:
        raise ValueError("Shape is None.")
    if hasattr(shape, "wrapped"):
        return shape.wrapped
    return shape


def _hex_to_rgb(hex_color: str | None) -> tuple[int, int, int]:
    s = (hex_color or "#6E8FA8").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    if len(s) != 6:
        return (110, 143, 168)
    try:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    except ValueError:
        return (110, 143, 168)


def _hex_to_3mf_color(hex_color: str | None) -> str:
    r, g, b = _hex_to_rgb(hex_color)
    return f"#{r:02X}{g:02X}{b:02X}FF"


def _to_trimesh(entry: Any) -> trimesh.Trimesh:
    """Normalize a trimesh or wire-format mesh dict into a trimesh.Trimesh."""
    if isinstance(entry, trimesh.Trimesh):
        return entry.copy()
    if isinstance(entry, dict):
        mesh_obj = entry.get("mesh")
        if isinstance(mesh_obj, trimesh.Trimesh):
            return mesh_obj.copy()
        src = mesh_obj if isinstance(mesh_obj, dict) else entry
        pos = src.get("positions") or src.get("vertices") or []
        idx = src.get("indices") or src.get("faces") or []
        verts = np.asarray(pos, dtype=float).reshape(-1, 3) if len(pos) else np.zeros((0, 3))
        faces = np.asarray(idx, dtype=int).reshape(-1, 3) if len(idx) else np.zeros((0, 3), dtype=int)
        return trimesh.Trimesh(vertices=verts, faces=faces, process=False)
    raise TypeError(f"Unsupported mesh entry type: {type(entry)}")


def _euler_xyz_deg_to_mat3(rot_deg: list[float] | None) -> np.ndarray:
    if not rot_deg or len(rot_deg) != 3:
        return np.eye(3)
    rx, ry, rz = [math.radians(float(a)) for a in rot_deg]
    cx, sx = math.cos(rx), math.sin(rx)
    cy, sy = math.cos(ry), math.sin(ry)
    cz, sz = math.cos(rz), math.sin(rz)
    Rx = np.array([[1.0, 0.0, 0.0], [0.0, cx, -sx], [0.0, sx, cx]])
    Ry = np.array([[cy, 0.0, sy], [0.0, 1.0, 0.0], [-sy, 0.0, cy]])
    Rz = np.array([[cz, -sz, 0.0], [sz, cz, 0.0], [0.0, 0.0, 1.0]])
    return Rz @ Ry @ Rx


def _safe_filename(name: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in (name or "part"))
    return cleaned.strip("_") or "part"


# ---------------------------------------------------------------------------
# STEP export (clean fresh OCCT Compound — zero residual leakage)
# ---------------------------------------------------------------------------


_OCCT_MESSENGER_LOCK = __import__("threading").Lock()


def silence_occt_messenger() -> Any:
    """Thread-safe context manager silencing OCCT's default messenger without altering fd 1.

    Temporarily raises printer trace level and detaches registered printers on
    ``Message.DefaultMessenger_s()`` under a module lock so STEP transfer/read banners
    never leak onto stdout/stderr or hijack concurrent threads' file descriptors.
    """
    import contextlib

    @contextlib.contextmanager
    def _ctx() -> Any:
        with _OCCT_MESSENGER_LOCK:
            messenger = None
            saved: list[tuple[Any, Any]] = []
            try:
                from OCP.Message import Message, Message_Gravity

                messenger = Message.DefaultMessenger_s()
                printers = messenger.Printers()
                for i in range(1, printers.Length() + 1):
                    printer = printers.Value(i)
                    saved.append((printer, printer.GetTraceLevel()))
                for printer, _ in saved:
                    printer.SetTraceLevel(Message_Gravity.Message_Fail)
                    messenger.RemovePrinter(printer)
            except Exception:
                saved = []
            try:
                yield
            finally:
                if messenger is not None and saved:
                    for printer, level in saved:
                        try:
                            printer.SetTraceLevel(level)
                            messenger.AddPrinter(printer)
                        except Exception:
                            pass

    return _ctx()


def _silence_occt_stdout() -> Any:
    """Backwards-compatible alias for :func:`silence_occt_messenger`."""
    return silence_occt_messenger()


def export_step(shapes: list[tuple[str, Any]], out_path: Path) -> Path:
    """Export ONLY the provided active (name, shape) pairs into a brand-new AP214 STEP file."""
    from OCP.BRep import BRep_Builder
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
    from OCP.TopoDS import TopoDS_Compound

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    active = [(name, _unwrap_topo_shape(sh)) for name, sh in shapes if sh is not None]
    if not active:
        raise ValueError("Cannot export empty STEP assembly: no active shapes provided.")

    with _silence_occt_stdout():
        # Use a fresh STEP writer and fresh XCAF/Compound container so deleted parts can never leak.
        try:
            from OCP.STEPCAFControl import STEPCAFControl_Writer
            from OCP.TCollection import TCollection_ExtendedString
            from OCP.TDataStd import TDataStd_Name
            from OCP.TDocStd import TDocStd_Document
            from OCP.XCAFDoc import XCAFDoc_DocumentTool

            Interface_Static.SetCVal_s("write.step.schema", "AP214")
            Interface_Static.SetCVal_s("write.step.unit", "MM")
            doc = TDocStd_Document(TCollection_ExtendedString("MDTV-XCAF"))
            shape_tool = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())

            for name, topo in active:
                label = shape_tool.AddShape(topo, False)
                TDataStd_Name.Set_s(label, TCollection_ExtendedString(str(name)))

            writer = STEPCAFControl_Writer()
            writer.SetNameMode(True)
            writer.SetColorMode(True)
            if not writer.Transfer(doc, STEPControl_AsIs):
                raise RuntimeError("STEPCAFControl_Writer.Transfer failed.")
            status = writer.Write(str(out_path))
            if status != IFSelect_RetDone:
                raise RuntimeError(f"STEPCAFControl_Writer.Write failed with status {status}.")
            return out_path
        except Exception:
            # Clean fallback to direct STEPControl_Writer on a brand-new Compound.
            builder = BRep_Builder()
            comp = TopoDS_Compound()
            builder.MakeCompound(comp)
            for _, topo in active:
                builder.Add(comp, topo)

            Interface_Static.SetCVal_s("write.step.schema", "AP214")
            Interface_Static.SetCVal_s("write.step.unit", "MM")
            writer = STEPControl_Writer()
            status = writer.Transfer(comp, STEPControl_AsIs)
            if status != IFSelect_RetDone:
                raise RuntimeError(f"STEPControl_Writer.Transfer failed with status {status}.")
            status = writer.Write(str(out_path))
            if status != IFSelect_RetDone:
                raise RuntimeError(f"STEPControl_Writer.Write failed with status {status}.")
            return out_path


# ---------------------------------------------------------------------------
# STL export (binary watertight)
# ---------------------------------------------------------------------------


def export_stl(meshes: list[trimesh.Trimesh], out_path: Path) -> Path:
    """Export one or more meshes as a binary watertight STL."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    valid: list[trimesh.Trimesh] = []
    for m in meshes:
        tm = _to_trimesh(m)
        if len(tm.vertices) == 0 or len(tm.faces) == 0:
            continue
        if not tm.is_watertight:
            try:
                tm.merge_vertices()
                trimesh.repair.fill_holes(tm)
                trimesh.repair.fix_normals(tm)
            except Exception:
                pass
        valid.append(tm)

    if not valid:
        raise ValueError("No valid triangle meshes provided for STL export.")

    combined = valid[0] if len(valid) == 1 else trimesh.util.concatenate(valid)
    combined.export(str(out_path), file_type="stl")
    return out_path


# ---------------------------------------------------------------------------
# 3MF export (OPC ZIP with basematerials + build placement transforms)
# ---------------------------------------------------------------------------


def export_3mf(
    parts_meshes: list[dict],
    bed_layout: dict | None,
    out_path: Path,
) -> Path:
    """Export parts into a spec-compliant OPC 3MF package with colors and bed placements."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if bed_layout is not None and hasattr(bed_layout, "model_dump"):
        bed_layout = bed_layout.model_dump()

    placement_map: dict[str, dict[str, Any]] = {}
    if isinstance(bed_layout, dict):
        for p in bed_layout.get("placements") or []:
            pid = str(p.get("partId") or "")
            if pid:
                placement_map[pid] = p

    NS_CORE = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
    model = ET.Element(
        "model",
        {
            "unit": "millimeter",
            "xml:lang": "en-US",
            "xmlns": NS_CORE,
        },
    )
    metadata_title = ET.SubElement(model, "metadata", {"name": "Title"})
    metadata_title.text = "Antigravity 3D Builds Export"

    resources = ET.SubElement(model, "resources")
    basemats = ET.SubElement(resources, "basematerials", {"id": "1"})

    build_el = ET.SubElement(model, "build")

    obj_id = 2
    mat_idx = 0
    for entry in parts_meshes:
        pid = str(entry.get("id") or entry.get("partId") or entry.get("name") or f"part_{obj_id}")
        pname = str(entry.get("name") or pid)
        hex_color = _hex_to_3mf_color(entry.get("color"))
        tm = _to_trimesh(entry)
        if len(tm.vertices) == 0 or len(tm.faces) == 0:
            continue

        ET.SubElement(basemats, "base", {"name": pname, "displaycolor": hex_color})

        obj_el = ET.SubElement(
            resources,
            "object",
            {
                "id": str(obj_id),
                "name": pname,
                "type": "model",
                "pid": "1",
                "pindex": str(mat_idx),
            },
        )
        mesh_el = ET.SubElement(obj_el, "mesh")
        verts_el = ET.SubElement(mesh_el, "vertices")
        for v in tm.vertices:
            ET.SubElement(
                verts_el,
                "vertex",
                {"x": f"{float(v[0]):.5f}", "y": f"{float(v[1]):.5f}", "z": f"{float(v[2]):.5f}"},
            )
        tris_el = ET.SubElement(mesh_el, "triangles")
        for f in tm.faces:
            ET.SubElement(
                tris_el,
                "triangle",
                {"v1": str(int(f[0])), "v2": str(int(f[1])), "v3": str(int(f[2]))},
            )

        item_attrs: dict[str, str] = {"objectid": str(obj_id)}
        pl = placement_map.get(pid) or placement_map.get(pname)
        if pl:
            R = _euler_xyz_deg_to_mat3(pl.get("rotationDeg"))
            t = pl.get("position") or [0.0, 0.0, 0.0]
            # 3MF transform is row-vector 4x3 affine matrix (R^T followed by translation row).
            vals = [
                R[0, 0], R[1, 0], R[2, 0],
                R[0, 1], R[1, 1], R[2, 1],
                R[0, 2], R[1, 2], R[2, 2],
                float(t[0]), float(t[1]), float(t[2]),
            ]
            item_attrs["transform"] = " ".join(f"{v:.6f}" for v in vals)
        ET.SubElement(build_el, "item", item_attrs)

        obj_id += 1
        mat_idx += 1

    if obj_id == 2:
        raise ValueError("No valid meshes provided for 3MF export.")

    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
        '  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
        '  <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>\n'
        "</Types>\n"
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Target="/3D/3dmodel.model" Id="rel0" '
        'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>\n'
        "</Relationships>\n"
    )
    model_xml = ET.tostring(model, encoding="utf-8", xml_declaration=True)

    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml.encode("utf-8"))
        zf.writestr("_rels/.rels", rels_xml.encode("utf-8"))
        zf.writestr("3D/3dmodel.model", model_xml)

    return out_path


# ---------------------------------------------------------------------------
# GLB export
# ---------------------------------------------------------------------------


def export_glb(parts_meshes: list[dict], out_path: Path) -> Path:
    """Export one or more colored part meshes as a binary glTF (.glb) file."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    scene = trimesh.Scene()
    count = 0
    for idx, entry in enumerate(parts_meshes):
        pname = str(entry.get("name") or entry.get("id") or f"part_{idx}")
        tm = _to_trimesh(entry)
        if len(tm.vertices) == 0 or len(tm.faces) == 0:
            continue
        r, g, b = _hex_to_rgb(entry.get("color"))
        rgba = np.array([r, g, b, 255], dtype=np.uint8)
        tm.visual = trimesh.visual.ColorVisuals(
            mesh=tm,
            face_colors=np.tile(rgba, (len(tm.faces), 1)),
        )
        scene.add_geometry(tm, node_name=pname, geom_name=pname)
        count += 1

    if count == 0:
        raise ValueError("No valid meshes provided for GLB export.")

    glb_bytes = scene.export(file_type="glb")
    out_path.write_bytes(glb_bytes)
    return out_path


# ---------------------------------------------------------------------------
# OpenCascade HLR 2D projection helpers
# ---------------------------------------------------------------------------


def _shape_bbox_mm(topo_shape: Any) -> tuple[np.ndarray, np.ndarray]:
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(topo_shape, box)
    mn = box.CornerMin()
    mx = box.CornerMax()
    return (
        np.array([float(mn.X()), float(mn.Y()), float(mn.Z())], dtype=float),
        np.array([float(mx.X()), float(mx.Y()), float(mx.Z())], dtype=float),
    )


def _extract_compound_polylines(compound: Any, deflection: float = 0.25) -> list[list[tuple[float, float]]]:
    """Sample every 3D curve inside an HLR output compound into 2D (x, y) polylines."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepLib import BRepLib
    from OCP.GCPnts import GCPnts_QuasiUniformDeflection
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    if compound is None or compound.IsNull():
        return []

    polylines: list[list[tuple[float, float]]] = []
    exp = TopExp_Explorer(compound, TopAbs_EDGE)
    while exp.More():
        edge = TopoDS.Edge(exp.Current())
        exp.Next()
        try:
            BRepLib.BuildCurve3d_s(edge)
            curve = BRepAdaptor_Curve(edge)
            disc = GCPnts_QuasiUniformDeflection(curve, deflection)
            if disc.IsDone() and disc.NbPoints() >= 2:
                pts = []
                for i in range(1, disc.NbPoints() + 1):
                    p = disc.Value(i)
                    pts.append((float(p.X()), float(p.Y())))
                polylines.append(pts)
            else:
                p0 = curve.Value(curve.FirstParameter())
                p1 = curve.Value(curve.LastParameter())
                polylines.append([(float(p0.X()), float(p0.Y())), (float(p1.X()), float(p1.Y()))])
        except Exception:
            continue
    return polylines


def _hlr_project_view(
    topo_shape: Any,
    normal: tuple[float, float, float],
    x_dir: tuple[float, float, float],
    deflection: float = 0.25,
) -> dict[str, Any]:
    """Project a 3D shape into 2D visible and hidden line polylines using OCP HLRBRep."""
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.HLRAlgo import HLRAlgo_Projector
    from OCP.HLRBRep import HLRBRep_Algo, HLRBRep_HLRToShape

    hlr = HLRBRep_Algo()
    hlr.Add(topo_shape)
    ax2 = gp_Ax2(gp_Pnt(0.0, 0.0, 0.0), gp_Dir(*normal), gp_Dir(*x_dir))
    hlr.Projector(HLRAlgo_Projector(ax2))
    hlr.Update()
    hlr.Hide()

    h2s = HLRBRep_HLRToShape(hlr)
    visible: list[list[tuple[float, float]]] = []
    hidden: list[list[tuple[float, float]]] = []

    for getter in (h2s.VCompound, h2s.Rg1LineVCompound, h2s.OutLineVCompound):
        try:
            comp = getter()
            visible.extend(_extract_compound_polylines(comp, deflection=deflection))
        except Exception:
            pass

    for getter in (h2s.HCompound, h2s.OutLineHCompound):
        try:
            comp = getter()
            hidden.extend(_extract_compound_polylines(comp, deflection=deflection))
        except Exception:
            pass

    all_pts = [pt for pl in (visible + hidden) for pt in pl]
    if all_pts:
        xs = [p[0] for p in all_pts]
        ys = [p[1] for p in all_pts]
        vmin_x, vmax_x = min(xs), max(xs)
        vmin_y, vmax_y = min(ys), max(ys)
    else:
        vmin_x = vmax_x = vmin_y = vmax_y = 0.0

    # Shift polylines so the view's lower-left corner sits at (0, 0).
    vis_shifted = [[(x - vmin_x, y - vmin_y) for (x, y) in pl] for pl in visible]
    hid_shifted = [[(x - vmin_x, y - vmin_y) for (x, y) in pl] for pl in hidden]

    return {
        "visible": vis_shifted,
        "hidden": hid_shifted,
        "width": max(vmax_x - vmin_x, 0.0),
        "height": max(vmax_y - vmin_y, 0.0),
    }


def _dedupe_segments(polylines: list[list[tuple[float, float]]], tol: float = 0.05) -> list[list[tuple[float, float]]]:
    """Remove duplicate collinear tiny overlaps that HLR sometimes emits twice."""
    seen: set[tuple[int, int, int, int, int]] = set()
    scale = 1.0 / max(tol, 1e-4)
    out: list[list[tuple[float, float]]] = []
    for pl in polylines:
        if len(pl) < 2:
            continue
        p0, p1 = pl[0], pl[-1]
        a = (round(p0[0] * scale), round(p0[1] * scale))
        b = (round(p1[0] * scale), round(p1[1] * scale))
        key = (*min(a, b), *max(a, b), len(pl))
        if key in seen:
            continue
        seen.add(key)
        out.append(pl)
    return out


def _pick_standard_scale(fit_ratio: float) -> float:
    standards = [5.0, 2.0, 1.0, 0.5, 0.25, 0.2, 0.1, 0.05, 0.02, 0.01]
    for s in standards:
        if s <= fit_ratio + 1e-6:
            return s
    return round(max(fit_ratio, 0.005), 3)


def _format_scale(scale: float) -> str:
    if scale >= 1.0:
        if abs(scale - round(scale)) < 1e-3:
            return f"{int(round(scale))}:1"
        return f"{scale:.2f}:1"
    inv = 1.0 / max(scale, 1e-6)
    if abs(inv - round(inv)) < 0.05:
        return f"1:{int(round(inv))}"
    return f"1:{inv:.2f}"


# ---------------------------------------------------------------------------
# 2D Engineering Drawing (Vector PDF + 1:1 Layered DXF)
# ---------------------------------------------------------------------------


def _write_layered_dxf(
    views: dict[str, dict[str, Any]],
    dims_mm: tuple[float, float, float],
    part_name: str,
    title: str,
    material: str,
    out_path: Path,
) -> Path:
    """Write a 1:1 millimeter R2010 DXF with OUTLINE/HIDDEN/CENTER/DIMENSIONS/HATCH/TITLEBLOCK."""
    doc = ezdxf.new("R2010", setup=True)
    doc.header["$INSUNITS"] = 4  # millimeters
    doc.header["$MEASUREMENT"] = 1  # metric

    # Define standard engineering layers.
    layer_specs = [
        ("OUTLINE", 7, "Continuous", 35),
        ("HIDDEN", 8, "DASHED", 18),
        ("CENTER", 1, "CENTER", 13),
        ("DIMENSIONS", 3, "Continuous", 18),
        ("HATCH", 9, "Continuous", 13),
        ("TITLEBLOCK", 5, "Continuous", 25),
    ]
    for lname, color, ltype, lw in layer_specs:
        if lname not in doc.layers:
            doc.layers.add(lname, color=color, linetype=ltype, lineweight=lw)

    msp = doc.modelspace()

    front = views["front"]
    top = views["top"]
    right = views["right"]
    iso = views["iso"]

    gap = max(max(dims_mm) * 0.35, 25.0)
    # Third-angle orthographic arrangement in true 1:1 mm space.
    ox_front, oy_front = 0.0, 0.0
    ox_top, oy_top = 0.0, front["height"] + gap
    ox_right, oy_right = front["width"] + gap, 0.0
    ox_iso, oy_iso = front["width"] + gap, front["height"] + gap

    placements = [
        ("FRONT VIEW", front, ox_front, oy_front),
        ("TOP VIEW", top, ox_top, oy_top),
        ("RIGHT VIEW", right, ox_right, oy_right),
        ("ISOMETRIC VIEW", iso, ox_iso, oy_iso),
    ]

    dim_txt_h = max(min(max(dims_mm) * 0.045, 6.0), 2.5)
    dim_style_override = {
        "dimtxt": dim_txt_h,
        "dimasz": dim_txt_h * 0.9,
        "dimexo": dim_txt_h * 0.4,
        "dimexe": dim_txt_h * 0.6,
        "dimgap": dim_txt_h * 0.35,
        "dimdec": 2,
    }

    for label, vdata, ox, oy in placements:
        for pl in _dedupe_segments(vdata["visible"]):
            pts = [(ox + x, oy + y) for (x, y) in pl]
            if len(pts) == 2:
                msp.add_line(pts[0], pts[1], dxfattribs={"layer": "OUTLINE"})
            else:
                msp.add_lwpolyline(pts, dxfattribs={"layer": "OUTLINE"})
        for pl in _dedupe_segments(vdata["hidden"]):
            pts = [(ox + x, oy + y) for (x, y) in pl]
            if len(pts) == 2:
                msp.add_line(pts[0], pts[1], dxfattribs={"layer": "HIDDEN"})
            else:
                msp.add_lwpolyline(pts, dxfattribs={"layer": "HIDDEN"})

        # Add orthogonal centerlines on orthographic views.
        if label != "ISOMETRIC VIEW" and vdata["width"] > 1.0 and vdata["height"] > 1.0:
            ext = min(max(vdata["width"], vdata["height"]) * 0.08, 6.0)
            cx = ox + vdata["width"] * 0.5
            cy = oy + vdata["height"] * 0.5
            msp.add_line((ox - ext, cy), (ox + vdata["width"] + ext, cy), dxfattribs={"layer": "CENTER"})
            msp.add_line((cx, oy - ext), (cx, oy + vdata["height"] + ext), dxfattribs={"layer": "CENTER"})

        # View label.
        msp.add_text(
            label,
            height=dim_txt_h * 0.95,
            dxfattribs={"layer": "TITLEBLOCK", "insert": (ox, oy - dim_txt_h * 2.2)},
        )

    # Real linear DIMENSION entities measuring exact projected width, height, and depth.
    dim_offset = max(max(dims_mm) * 0.14, 10.0)
    if front["width"] > 0.1:
        dim = msp.add_linear_dim(
            base=(ox_front, oy_front - dim_offset - dim_txt_h * 1.8),
            p1=(ox_front, oy_front),
            p2=(ox_front + front["width"], oy_front),
            angle=0.0,
            dxfattribs={"layer": "DIMENSIONS"},
            override=dim_style_override,
        )
        dim.render()
    if front["height"] > 0.1:
        dim = msp.add_linear_dim(
            base=(ox_front - dim_offset, oy_front),
            p1=(ox_front, oy_front),
            p2=(ox_front, oy_front + front["height"]),
            angle=90.0,
            dxfattribs={"layer": "DIMENSIONS"},
            override=dim_style_override,
        )
        dim.render()
    if right["width"] > 0.1:
        dim = msp.add_linear_dim(
            base=(ox_right, oy_right - dim_offset - dim_txt_h * 1.8),
            p1=(ox_right, oy_right),
            p2=(ox_right + right["width"], oy_right),
            angle=0.0,
            dxfattribs={"layer": "DIMENSIONS"},
            override=dim_style_override,
        )
        dim.render()

    # Drawing frame + title block + subtle hatching accent bar.
    total_w = max(ox_right + right["width"], ox_iso + iso["width"]) + gap * 0.9
    total_h = max(oy_top + top["height"], oy_iso + iso["height"]) + gap * 0.9
    frame_min_x = -gap * 0.85
    frame_min_y = -gap * 0.95
    frame_max_x = total_w
    frame_max_y = total_h

    frame_pts = [
        (frame_min_x, frame_min_y),
        (frame_max_x, frame_min_y),
        (frame_max_x, frame_max_y),
        (frame_min_x, frame_max_y),
    ]
    msp.add_lwpolyline(frame_pts, close=True, dxfattribs={"layer": "TITLEBLOCK"})

    tb_w = min(max((frame_max_x - frame_min_x) * 0.42, 85.0), frame_max_x - frame_min_x)
    tb_h = max(dim_txt_h * 5.2, 20.0)
    tb_x0 = frame_max_x - tb_w
    tb_y0 = frame_min_y
    tb_pts = [(tb_x0, tb_y0), (frame_max_x, tb_y0), (frame_max_x, tb_y0 + tb_h), (tb_x0, tb_y0 + tb_h)]
    msp.add_lwpolyline(tb_pts, close=True, dxfattribs={"layer": "TITLEBLOCK"})
    hatch = msp.add_hatch(dxfattribs={"layer": "HATCH"})
    hatch.paths.add_polyline_path(
        [(tb_x0, tb_y0 + tb_h - 1.5), (frame_max_x, tb_y0 + tb_h - 1.5), (frame_max_x, tb_y0 + tb_h), (tb_x0, tb_y0 + tb_h)],
        is_closed=True,
    )
    hatch.set_pattern_fill("ANSI31", scale=0.4)

    msp.add_text(
        f"TITLE: {title or part_name}",
        height=dim_txt_h * 0.85,
        dxfattribs={"layer": "TITLEBLOCK", "insert": (tb_x0 + 3.0, tb_y0 + tb_h * 0.60)},
    )
    msp.add_text(
        f"PART: {part_name} | MAT: {material or 'UNSPECIFIED'} | UNITS: MM (1:1)",
        height=dim_txt_h * 0.62,
        dxfattribs={"layer": "TITLEBLOCK", "insert": (tb_x0 + 3.0, tb_y0 + tb_h * 0.28)},
    )

    auditor = doc.audit()
    if auditor.errors:
        raise RuntimeError(f"DXF audit failed with {len(auditor.errors)} error(s): {auditor.errors[:3]}")

    doc.saveas(str(out_path))
    return out_path


def _write_vector_pdf(
    views: dict[str, dict[str, Any]],
    dims_mm: tuple[float, float, float],
    part_name: str,
    title: str,
    material: str,
    sheet_size: str,
    out_path: Path,
) -> tuple[Path, str]:
    """Render a vector PDF engineering drawing with title block, tolerances, and dimensions."""
    page_base = A4 if sheet_size.strip().upper() == "A4" else A3
    page_size = landscape(page_base)
    pw_pt, ph_pt = page_size
    pw_mm = pw_pt / rl_mm
    ph_mm = ph_pt / rl_mm

    c = rl_canvas.Canvas(str(out_path), pagesize=page_size)
    c.setTitle(title or part_name)

    margin = 10.0
    tb_h = 28.0
    tb_w = 138.0

    # Outer border frame.
    c.setStrokeColor(rl_colors.HexColor("#1E293B"))
    c.setLineWidth(1.2)
    c.rect(margin * rl_mm, margin * rl_mm, (pw_mm - 2 * margin) * rl_mm, (ph_mm - 2 * margin) * rl_mm)

    # Drawing work area above title block.
    work_x0 = margin + 8.0
    work_y0 = margin + tb_h + 10.0
    work_w = pw_mm - 2 * margin - 16.0
    work_h = ph_mm - 2 * margin - tb_h - 18.0

    front = views["front"]
    top = views["top"]
    right = views["right"]
    iso = views["iso"]

    cell_gap = 20.0
    req_w = max(front["width"], top["width"], 1.0) + max(right["width"], iso["width"], 1.0) + cell_gap
    req_h = max(front["height"], right["height"], 1.0) + max(top["height"], iso["height"], 1.0) + cell_gap
    fit_ratio = min((work_w * 0.86) / req_w, (work_h * 0.86) / req_h)
    scale = _pick_standard_scale(fit_ratio)
    scale_label = _format_scale(scale)

    col_left_w = max(front["width"], top["width"]) * scale
    col_right_w = max(right["width"], iso["width"]) * scale
    row_bot_h = max(front["height"], right["height"]) * scale
    row_top_h = max(top["height"], iso["height"]) * scale

    start_x = work_x0 + max((work_w - (col_left_w + cell_gap + col_right_w)) * 0.5, 0.0)
    start_y = work_y0 + max((work_h - (row_bot_h + cell_gap + row_top_h)) * 0.5, 0.0)

    def _draw_view(vdata: dict[str, Any], ox_mm: float, oy_mm: float, label: str, draw_center: bool) -> None:
        # Hidden lines (dashed gray).
        c.setStrokeColor(rl_colors.HexColor("#64748B"))
        c.setLineWidth(0.45)
        c.setDash(3, 2)
        for pl in _dedupe_segments(vdata["hidden"]):
            if len(pl) < 2:
                continue
            p = c.beginPath()
            p.moveTo((ox_mm + pl[0][0] * scale) * rl_mm, (oy_mm + pl[0][1] * scale) * rl_mm)
            for x, y in pl[1:]:
                p.lineTo((ox_mm + x * scale) * rl_mm, (oy_mm + y * scale) * rl_mm)
            c.drawPath(p, stroke=1, fill=0)

        # Visible outlines (crisp solid dark ink).
        c.setDash()
        c.setStrokeColor(rl_colors.HexColor("#0F172A"))
        c.setLineWidth(0.95)
        for pl in _dedupe_segments(vdata["visible"]):
            if len(pl) < 2:
                continue
            p = c.beginPath()
            p.moveTo((ox_mm + pl[0][0] * scale) * rl_mm, (oy_mm + pl[0][1] * scale) * rl_mm)
            for x, y in pl[1:]:
                p.lineTo((ox_mm + x * scale) * rl_mm, (oy_mm + y * scale) * rl_mm)
            c.drawPath(p, stroke=1, fill=0)

        # Centerlines.
        if draw_center and vdata["width"] > 0.5 and vdata["height"] > 0.5:
            vw = vdata["width"] * scale
            vh = vdata["height"] * scale
            cx = ox_mm + vw * 0.5
            cy = oy_mm + vh * 0.5
            c.setStrokeColor(rl_colors.HexColor("#DC2626"))
            c.setLineWidth(0.35)
            c.setDash([8, 2, 1.5, 2])
            c.line((ox_mm - 4) * rl_mm, cy * rl_mm, (ox_mm + vw + 4) * rl_mm, cy * rl_mm)
            c.line(cx * rl_mm, (oy_mm - 4) * rl_mm, cx * rl_mm, (oy_mm + vh + 4) * rl_mm)
            c.setDash()

        c.setFillColor(rl_colors.HexColor("#334155"))
        c.setFont("Helvetica-Bold", 7.5)
        c.drawString(ox_mm * rl_mm, (oy_mm - 9.0) * rl_mm, label)

    def _draw_dim_h(x0_mm: float, x1_mm: float, y_ref_mm: float, y_line_mm: float, text: str) -> None:
        c.setStrokeColor(rl_colors.HexColor("#0F766E"))
        c.setFillColor(rl_colors.HexColor("#0F766E"))
        c.setLineWidth(0.45)
        c.setDash()
        c.line(x0_mm * rl_mm, y_ref_mm * rl_mm, x0_mm * rl_mm, (y_line_mm - 1.5) * rl_mm)
        c.line(x1_mm * rl_mm, y_ref_mm * rl_mm, x1_mm * rl_mm, (y_line_mm - 1.5) * rl_mm)
        c.line(x0_mm * rl_mm, y_line_mm * rl_mm, x1_mm * rl_mm, y_line_mm * rl_mm)
        # Arrow ticks.
        for ax, sgn in ((x0_mm, 1.0), (x1_mm, -1.0)):
            c.line(ax * rl_mm, y_line_mm * rl_mm, (ax + sgn * 1.8) * rl_mm, (y_line_mm + 0.7) * rl_mm)
            c.line(ax * rl_mm, y_line_mm * rl_mm, (ax + sgn * 1.8) * rl_mm, (y_line_mm - 0.7) * rl_mm)
        c.setFont("Helvetica", 6.8)
        c.drawCentredString(((x0_mm + x1_mm) * 0.5) * rl_mm, (y_line_mm + 1.2) * rl_mm, text)

    def _draw_dim_v(x_ref_mm: float, x_line_mm: float, y0_mm: float, y1_mm: float, text: str) -> None:
        c.setStrokeColor(rl_colors.HexColor("#0F766E"))
        c.setFillColor(rl_colors.HexColor("#0F766E"))
        c.setLineWidth(0.45)
        c.setDash()
        c.line(x_ref_mm * rl_mm, y0_mm * rl_mm, (x_line_mm - 1.5) * rl_mm, y0_mm * rl_mm)
        c.line(x_ref_mm * rl_mm, y1_mm * rl_mm, (x_line_mm - 1.5) * rl_mm, y1_mm * rl_mm)
        c.line(x_line_mm * rl_mm, y0_mm * rl_mm, x_line_mm * rl_mm, y1_mm * rl_mm)
        for ay, sgn in ((y0_mm, 1.0), (y1_mm, -1.0)):
            c.line(x_line_mm * rl_mm, ay * rl_mm, (x_line_mm + 0.7) * rl_mm, (ay + sgn * 1.8) * rl_mm)
            c.line(x_line_mm * rl_mm, ay * rl_mm, (x_line_mm - 0.7) * rl_mm, (ay + sgn * 1.8) * rl_mm)
        c.saveState()
        c.translate((x_line_mm - 1.4) * rl_mm, ((y0_mm + y1_mm) * 0.5) * rl_mm)
        c.rotate(90)
        c.setFont("Helvetica", 6.8)
        c.drawCentredString(0, 0, text)
        c.restoreState()

    fx, fy = start_x, start_y
    tx, ty = start_x, start_y + row_bot_h + cell_gap
    rx, ry = start_x + col_left_w + cell_gap, start_y
    ix, iy = start_x + col_left_w + cell_gap, start_y + row_bot_h + cell_gap

    _draw_view(front, fx, fy, "FRONT VIEW", True)
    _draw_view(top, tx, ty, "TOP VIEW", True)
    _draw_view(right, rx, ry, "RIGHT VIEW", True)
    _draw_view(iso, ix, iy, "ISOMETRIC VIEW", False)

    if front["width"] > 0.1:
        _draw_dim_h(fx, fx + front["width"] * scale, fy, fy - 4.5, f"{front['width']:.2f} mm")
    if front["height"] > 0.1:
        _draw_dim_v(fx, fx - 5.5, fy, fy + front["height"] * scale, f"{front['height']:.2f} mm")
    if right["width"] > 0.1:
        _draw_dim_h(rx, rx + right["width"] * scale, ry, ry - 4.5, f"{right['width']:.2f} mm")

    # Title block in bottom-right corner.
    tb_x = pw_mm - margin - tb_w
    tb_y = margin
    c.setStrokeColor(rl_colors.HexColor("#1E293B"))
    c.setFillColor(rl_colors.HexColor("#F8FAFC"))
    c.setLineWidth(0.9)
    c.rect(tb_x * rl_mm, tb_y * rl_mm, tb_w * rl_mm, tb_h * rl_mm, stroke=1, fill=1)
    c.line(tb_x * rl_mm, (tb_y + 14) * rl_mm, (tb_x + tb_w) * rl_mm, (tb_y + 14) * rl_mm)
    c.line((tb_x + 76) * rl_mm, tb_y * rl_mm, (tb_x + 76) * rl_mm, (tb_y + 14) * rl_mm)

    c.setFillColor(rl_colors.HexColor("#0F172A"))
    c.setFont("Helvetica-Bold", 11)
    c.drawString((tb_x + 4) * rl_mm, (tb_y + 20) * rl_mm, title or part_name)
    c.setFont("Helvetica", 7.5)
    c.drawString((tb_x + 4) * rl_mm, (tb_y + 16) * rl_mm, f"Part: {part_name}   |   Material: {material or 'Unspecified'}")
    c.drawString(
        (tb_x + 4) * rl_mm,
        (tb_y + 9) * rl_mm,
        f"Overall: {dims_mm[0]:.2f} × {dims_mm[1]:.2f} × {dims_mm[2]:.2f} mm",
    )
    c.drawString((tb_x + 4) * rl_mm, (tb_y + 4) * rl_mm, "General Tolerance: ±0.2 mm   |   Units: mm")
    c.drawString((tb_x + 79) * rl_mm, (tb_y + 9) * rl_mm, f"Scale: {scale_label}   Sheet: {sheet_size.upper()}")
    c.drawString((tb_x + 79) * rl_mm, (tb_y + 4) * rl_mm, "Projection: Third-Angle   3D Builds")

    c.showPage()
    c.save()
    return out_path, scale_label


def generate_drawing(
    shape: Any,
    part_name: str,
    out_dir: Path,
    sheet_size: str = "A3",
    formats: list[str] | None = None,
    title: str = "",
    material: str = "",
) -> dict:
    """Generate OpenCascade HLR orthographic vector PDF and/or 1:1 layered DXF drawing."""
    if formats is None:
        formats = ["pdf", "dxf"]
    norm_formats = {f.strip().lower().lstrip(".") for f in formats}

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    topo = _unwrap_topo_shape(shape)

    bmin, bmax = _shape_bbox_mm(topo)
    dims = bmax - bmin
    dims_tuple = (float(dims[0]), float(dims[1]), float(dims[2]))
    deflection = max(min(float(np.max(dims)) * 0.004, 0.5), 0.05)

    # Third-angle projection axes: Front (+Y normal looking at XZ), Top (+Z looking at XY), Right (+X looking at YZ).
    views = {
        "front": _hlr_project_view(topo, normal=(0.0, -1.0, 0.0), x_dir=(1.0, 0.0, 0.0), deflection=deflection),
        "top": _hlr_project_view(topo, normal=(0.0, 0.0, 1.0), x_dir=(1.0, 0.0, 0.0), deflection=deflection),
        "right": _hlr_project_view(topo, normal=(1.0, 0.0, 0.0), x_dir=(0.0, 1.0, 0.0), deflection=deflection),
        "iso": _hlr_project_view(topo, normal=(1.0, -1.0, 0.8), x_dir=(1.0, 1.0, 0.0), deflection=deflection),
    }

    stem = _safe_filename(part_name)
    pdf_path: str | None = None
    dxf_path: str | None = None
    scale_label = "1:1"

    if "pdf" in norm_formats:
        pdf_out = out_dir / f"{stem}_drawing.pdf"
        _, scale_label = _write_vector_pdf(views, dims_tuple, part_name, title, material, sheet_size, pdf_out)
        pdf_path = str(pdf_out)

    if "dxf" in norm_formats:
        dxf_out = out_dir / f"{stem}_drawing.dxf"
        _write_layered_dxf(views, dims_tuple, part_name, title, material, dxf_out)
        dxf_path = str(dxf_out)

    return {
        "partId": part_name,
        "sheetSize": sheet_size.upper(),
        "title": title or part_name,
        "material": material,
        "scale": scale_label,
        "pdfPath": pdf_path,
        "dxfPath": dxf_path,
        "dimensionsMm": {
            "x": round(dims_tuple[0], 3),
            "y": round(dims_tuple[1], 3),
            "z": round(dims_tuple[2], 3),
        },
    }


# ---------------------------------------------------------------------------
# 1:1 DIY printable templates (SVG + tiled A4 / Letter PDF)
# ---------------------------------------------------------------------------


def _write_template_svg(view: dict[str, Any], part_name: str, out_path: Path) -> Path:
    from xml.sax.saxutils import escape as xml_escape

    margin = 12.0
    w = max(view["width"], 10.0) + 2 * margin
    h = max(view["height"], 10.0) + 2 * margin + 12.0
    safe_label = xml_escape(str(part_name), {'"': "&quot;", "'": "&apos;"})

    svg_lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w:.2f}mm" height="{h:.2f}mm" viewBox="0 0 {w:.2f} {h:.2f}">',
        f'  <title>{safe_label} 1:1 Template</title>',
        f'  <g fill="none" stroke-linecap="round" stroke-linejoin="round">',
    ]
    # Flip Y for SVG top-down coords so template matches physical part orientation.
    y_base = margin + view["height"]

    for pl in _dedupe_segments(view["hidden"]):
        d = " ".join(f"{'M' if i == 0 else 'L'} {margin + x:.3f} {y_base - y:.3f}" for i, (x, y) in enumerate(pl))
        svg_lines.append(f'    <path d="{d}" stroke="#64748B" stroke-width="0.25" stroke-dasharray="2,1.5"/>')
    for pl in _dedupe_segments(view["visible"]):
        d = " ".join(f"{'M' if i == 0 else 'L'} {margin + x:.3f} {y_base - y:.3f}" for i, (x, y) in enumerate(pl))
        svg_lines.append(f'    <path d="{d}" stroke="#0F172A" stroke-width="0.45"/>')

    # 50 mm (or 25 mm if small) calibration bar.
    bar_len = 50.0 if w >= 74.0 else 25.0
    bar_y = h - 7.0
    svg_lines.append(f'    <line x1="{margin:.2f}" y1="{bar_y:.2f}" x2="{margin + bar_len:.2f}" y2="{bar_y:.2f}" stroke="#0F766E" stroke-width="0.5"/>')
    svg_lines.append(f'    <line x1="{margin:.2f}" y1="{bar_y - 2:.2f}" x2="{margin:.2f}" y2="{bar_y + 2:.2f}" stroke="#0F766E" stroke-width="0.5"/>')
    svg_lines.append(f'    <line x1="{margin + bar_len:.2f}" y1="{bar_y - 2:.2f}" x2="{margin + bar_len:.2f}" y2="{bar_y + 2:.2f}" stroke="#0F766E" stroke-width="0.5"/>')
    svg_lines.append(
        f'    <text x="{margin + bar_len + 2.5:.2f}" y="{bar_y + 1.2:.2f}" '
        f'font-family="sans-serif" font-size="3.2" fill="#0F172A" stroke="none">'
        f'{safe_label} — Scale Check: {bar_len:.0f} mm (print at 100%)</text>'
    )
    svg_lines.append("  </g>")
    svg_lines.append("</svg>")

    out_path.write_text("\n".join(svg_lines) + "\n", encoding="utf-8")
    return out_path


def _write_tiled_template_pdf(
    view: dict[str, Any],
    part_name: str,
    paper_size: str,
    out_path: Path,
) -> int:
    page_size = LETTER if paper_size.strip().lower() == "letter" else A4
    pw_pt, ph_pt = page_size
    pw_mm = pw_pt / rl_mm
    ph_mm = ph_pt / rl_mm

    margin = 12.0
    overlap = 10.0
    tile_w = pw_mm - 2 * margin
    tile_h = ph_mm - 2 * margin - 14.0  # room for header/ruler
    step_x = max(tile_w - overlap, 20.0)
    step_y = max(tile_h - overlap, 20.0)

    part_w = max(view["width"], 1.0)
    part_h = max(view["height"], 1.0)
    cols = max(1, int(math.ceil((part_w - overlap) / step_x)))
    rows = max(1, int(math.ceil((part_h - overlap) / step_y)))

    c = rl_canvas.Canvas(str(out_path), pagesize=page_size)
    c.setTitle(f"{part_name} 1:1 Tiled Template")

    vis_segs = _dedupe_segments(view["visible"])
    hid_segs = _dedupe_segments(view["hidden"])

    for r in range(rows):
        for col in range(cols):
            ox_part = col * step_x
            oy_part = r * step_y

            # Clip to tile region.
            c.saveState()
            clip = c.beginPath()
            clip.rect(margin * rl_mm, (margin + 10.0) * rl_mm, tile_w * rl_mm, tile_h * rl_mm)
            c.clipPath(clip, stroke=0, fill=0)

            tx = margin - ox_part
            ty = margin + 10.0 - oy_part

            c.setStrokeColor(rl_colors.HexColor("#64748B"))
            c.setLineWidth(0.5)
            c.setDash(3, 2)
            for pl in hid_segs:
                p = c.beginPath()
                p.moveTo((tx + pl[0][0]) * rl_mm, (ty + pl[0][1]) * rl_mm)
                for x, y in pl[1:]:
                    p.lineTo((tx + x) * rl_mm, (ty + y) * rl_mm)
                c.drawPath(p, stroke=1, fill=0)

            c.setDash()
            c.setStrokeColor(rl_colors.HexColor("#0F172A"))
            c.setLineWidth(1.0)
            for pl in vis_segs:
                p = c.beginPath()
                p.moveTo((tx + pl[0][0]) * rl_mm, (ty + pl[0][1]) * rl_mm)
                for x, y in pl[1:]:
                    p.lineTo((tx + x) * rl_mm, (ty + y) * rl_mm)
                c.drawPath(p, stroke=1, fill=0)
            c.restoreState()

            # 10 mm alignment crosshairs at all 4 tile corners.
            c.setStrokeColor(rl_colors.HexColor("#475569"))
            c.setLineWidth(0.45)
            c.setDash()
            half_cross = 5.0
            for cx_mm in (margin, margin + tile_w):
                for cy_mm in (margin + 10.0, margin + 10.0 + tile_h):
                    c.line((cx_mm - half_cross) * rl_mm, cy_mm * rl_mm, (cx_mm + half_cross) * rl_mm, cy_mm * rl_mm)
                    c.line(cx_mm * rl_mm, (cy_mm - half_cross) * rl_mm, cx_mm * rl_mm, (cy_mm + half_cross) * rl_mm)

            # Page index + 50 mm scale check ruler.
            c.setFillColor(rl_colors.HexColor("#0F172A"))
            c.setFont("Helvetica-Bold", 8)
            c.drawString(
                margin * rl_mm,
                (ph_mm - margin + 2.5) * rl_mm,
                f"{part_name}  |  1:1 Template  |  Tile R{r + 1}C{col + 1} ({rows}×{cols})",
            )
            ry_bar = margin + 4.0
            c.setStrokeColor(rl_colors.HexColor("#0F766E"))
            c.setLineWidth(0.9)
            c.line(margin * rl_mm, ry_bar * rl_mm, (margin + 50.0) * rl_mm, ry_bar * rl_mm)
            c.line(margin * rl_mm, (ry_bar - 2) * rl_mm, margin * rl_mm, (ry_bar + 2) * rl_mm)
            c.line((margin + 50.0) * rl_mm, (ry_bar - 2) * rl_mm, (margin + 50.0) * rl_mm, (ry_bar + 2) * rl_mm)
            c.setFont("Helvetica", 7)
            c.drawString((margin + 53.0) * rl_mm, (ry_bar - 1.0) * rl_mm, "50 mm calibration — print at 100% / Actual Size")

            c.showPage()

    c.save()
    return rows * cols


def generate_diy_templates(
    parts_shapes: list[tuple[str, Any]],
    out_dir: Path,
    paper_size: str = "A4",
) -> list[dict]:
    """Generate 1:1 SVG and tiled A4/Letter multi-page PDF templates for each part."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict] = []

    for part_name, shape in parts_shapes:
        if shape is None:
            continue
        topo = _unwrap_topo_shape(shape)
        bmin, bmax = _shape_bbox_mm(topo)
        dims = bmax - bmin
        # Pick the flattest projection plane (largest projected area).
        areas = [
            (float(dims[0] * dims[1]), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0)),  # XY
            (float(dims[0] * dims[2]), (0.0, -1.0, 0.0), (1.0, 0.0, 0.0)),  # XZ
            (float(dims[1] * dims[2]), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)),  # YZ
        ]
        _, normal, x_dir = max(areas, key=lambda item: item[0])
        deflection = max(min(float(np.max(dims)) * 0.004, 0.5), 0.05)
        view = _hlr_project_view(topo, normal=normal, x_dir=x_dir, deflection=deflection)

        stem = _safe_filename(part_name)
        svg_path = out_dir / f"{stem}_template_1to1.svg"
        pdf_path = out_dir / f"{stem}_template_{paper_size.lower()}.pdf"
        _write_template_svg(view, part_name, svg_path)
        num_pages = _write_tiled_template_pdf(view, part_name, paper_size, pdf_path)

        results.append(
            {
                "name": part_name,
                "svgPath": str(svg_path),
                "pdfPath": str(pdf_path),
                "pages": num_pages,
                "sizeMm": [round(view["width"], 2), round(view["height"], 2)],
            }
        )

    return results
