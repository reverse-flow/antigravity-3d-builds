"""Importers for STEP, STL, 3MF, OBJ, DXF, and SVG files (from disk or base64 blobs)."""

from __future__ import annotations

import base64
import math
import zipfile
from pathlib import Path
from typing import Any

import build123d as bd
import ezdxf
import numpy as np
import trimesh

from .cad_adapter import _bbox_dict, _compute_overhang_pct, _estimate_min_wall_mm, trimesh_to_mesh_dict
from .models import PartSpec, get_material_props
from .storage import slugify

SUPPORTED_EXTENSIONS = {".step", ".stp", ".stl", ".3mf", ".obj", ".dxf", ".svg"}


def _import_step(path: Path, name: str) -> tuple[list[PartSpec], list[dict[str, Any]], dict[str, trimesh.Trimesh]]:
    from .exporters import silence_occt_messenger

    with silence_occt_messenger():
        shape = bd.import_step(str(path))
    children = list(getattr(shape, "children", None) or [])
    specs: list[PartSpec] = []
    if len(children) > 1:
        for i, ch in enumerate(children):
            lbl = getattr(ch, "label", "") or f"{name}_{i + 1}"
            specs.append(PartSpec(id=slugify(lbl), name=lbl, shape=ch))
    else:
        solids = list(shape.solids()) if hasattr(shape, "solids") else []
        if len(solids) > 1:
            for i, s in enumerate(solids):
                lbl = getattr(s, "label", "") or f"{name}_{i + 1}"
                specs.append(PartSpec(id=slugify(lbl), name=lbl, shape=s))
        else:
            specs.append(PartSpec(id=slugify(name), name=name, shape=shape))
    return specs, [], {}


def _trimesh_to_part_dict(
    pid: str,
    name: str,
    tm: trimesh.Trimesh,
    color: str = "#6E8FA8",
    material: str = "PLA",
) -> dict[str, Any]:
    if not tm.is_empty and not tm.is_winding_consistent:
        trimesh.repair.fix_normals(tm)
    b = tm.bounds if not tm.is_empty else np.zeros((2, 3))
    mn = [round(float(x), 4) for x in b[0]]
    mx = [round(float(x), 4) for x in b[1]]
    sz = [round(mx[i] - mn[i], 4) for i in range(3)]
    vol = abs(float(tm.volume)) if (not tm.is_empty and tm.is_watertight) else 0.0
    props = get_material_props(material)
    mass_g = vol * float(props["densityGCm3"]) / 1000.0
    com = [round(float(x), 4) for x in (tm.center_mass if tm.is_watertight else tm.centroid)] if not tm.is_empty else [0.0, 0.0, 0.0]
    return {
        "id": pid,
        "name": name,
        "color": color,
        "material": material,
        "visible": True,
        "fixed": False,
        "bbox": {"min": mn, "max": mx, "size": sz},
        "volumeMm3": round(vol, 4),
        "massG": round(mass_g, 4),
        "com": com,
        "inertia": None,
        "overhangPct": _compute_overhang_pct(tm),
        "watertight": bool(tm.is_watertight) if not tm.is_empty else False,
        "mesh": trimesh_to_mesh_dict(tm),
    }


def _import_mesh_file(path: Path, name: str) -> tuple[list[PartSpec], list[dict[str, Any]], dict[str, trimesh.Trimesh]]:
    parts_data: list[dict[str, Any]] = []
    meshes: dict[str, trimesh.Trimesh] = {}

    if path.suffix.lower() == ".3mf":
        parsed = _parse_3mf_parts(path, name)
        if parsed:
            for pid, lbl, tm, color in parsed:
                meshes[pid] = tm
                parts_data.append(_trimesh_to_part_dict(pid, lbl, tm, color=color))
            return [], parts_data, meshes

    loaded = trimesh.load(str(path), force=None)
    if isinstance(loaded, trimesh.Scene):
        for idx, (geom_name, geom) in enumerate(loaded.geometry.items()):
            if not isinstance(geom, trimesh.Trimesh) or geom.is_empty:
                continue
            lbl = geom_name or f"{name}_{idx + 1}"
            pid = slugify(lbl)
            meshes[pid] = geom
            parts_data.append(_trimesh_to_part_dict(pid, lbl, geom))
    elif isinstance(loaded, trimesh.Trimesh):
        pid = slugify(name)
        meshes[pid] = loaded
        parts_data.append(_trimesh_to_part_dict(pid, name, loaded))

    return [], parts_data, meshes


def _parse_3mf_parts(path: Path, default_name: str) -> list[tuple[str, str, trimesh.Trimesh, str]]:
    """Parse OPC 3MF ZIP directly (objects, basematerials colors, build item transforms)."""
    import xml.etree.ElementTree as ET

    results: list[tuple[str, str, trimesh.Trimesh, str]] = []
    try:
        with zipfile.ZipFile(path, "r") as zf:
            model_names = [n for n in zf.namelist() if n.lower().endswith(".model")]
            if not model_names:
                return []
            root = ET.fromstring(zf.read(model_names[0]))

            # Parse basematerials colors: (mat_id, pindex) -> #RRGGBB
            mat_colors: dict[tuple[str, int], str] = {}
            objects: dict[str, tuple[str, np.ndarray, np.ndarray, str]] = {}
            items: list[tuple[str, np.ndarray]] = []

            for elem in root.iter():
                tag = elem.tag.split("}")[-1]
                if tag == "basematerials":
                    mid = elem.attrib.get("id", "")
                    idx = 0
                    for base in elem:
                        if base.tag.split("}")[-1] == "base":
                            col = base.attrib.get("displaycolor", "#6E8FA8")
                            # Trim optional alpha byte (#RRGGBBAA -> #RRGGBB)
                            if len(col) == 9 and col.startswith("#"):
                                col = col[:7]
                            mat_colors[(mid, idx)] = col
                            idx += 1
                elif tag == "object":
                    oid = elem.attrib.get("id", "")
                    oname = elem.attrib.get("name") or f"{default_name}_{oid or len(objects) + 1}"
                    pid_ref = elem.attrib.get("pid", "")
                    pidx = int(elem.attrib.get("pindex", "0")) if elem.attrib.get("pindex") else 0
                    color = mat_colors.get((pid_ref, pidx), "#6E8FA8")
                    verts: list[list[float]] = []
                    faces: list[list[int]] = []
                    for sub in elem.iter():
                        stag = sub.tag.split("}")[-1]
                        if stag == "vertex":
                            verts.append([float(sub.attrib["x"]), float(sub.attrib["y"]), float(sub.attrib["z"])])
                        elif stag == "triangle":
                            faces.append([int(sub.attrib["v1"]), int(sub.attrib["v2"]), int(sub.attrib["v3"])])
                    if verts and faces:
                        objects[oid] = (oname, np.array(verts, dtype=np.float64), np.array(faces, dtype=np.int64), color)
                elif tag == "item":
                    oid = elem.attrib.get("objectid", "")
                    tf_str = elem.attrib.get("transform", "")
                    mat = np.eye(4, dtype=np.float64)
                    if tf_str:
                        vals = [float(x) for x in tf_str.split()]
                        if len(vals) == 12:
                            # 3MF row-vector affine matrix m00..m32
                            mat[:3, :3] = np.array(vals[:9]).reshape(3, 3).T
                            mat[:3, 3] = vals[9:12]
                    items.append((oid, mat))

            used_ids: set[str] = set()
            if items:
                for idx, (oid, mat) in enumerate(items):
                    if oid not in objects:
                        continue
                    oname, verts, faces, color = objects[oid]
                    tm = trimesh.Trimesh(vertices=verts.copy(), faces=faces.copy(), process=True)
                    tm.apply_transform(mat)
                    base_id = slugify(oname)
                    pid = base_id
                    k = 2
                    while pid in used_ids:
                        pid = f"{base_id}_{k}"
                        k += 1
                    used_ids.add(pid)
                    results.append((pid, oname, tm, color))
            else:
                for oid, (oname, verts, faces, color) in objects.items():
                    tm = trimesh.Trimesh(vertices=verts.copy(), faces=faces.copy(), process=True)
                    base_id = slugify(oname)
                    pid = base_id
                    k = 2
                    while pid in used_ids:
                        pid = f"{base_id}_{k}"
                        k += 1
                    used_ids.add(pid)
                    results.append((pid, oname, tm, color))
    except Exception:
        return []
    return results


def _import_dxf(path: Path, name: str, extrude_mm: float = 3.0) -> tuple[list[PartSpec], list[dict[str, Any]], dict[str, trimesh.Trimesh]]:
    doc = ezdxf.readfile(str(path))
    msp = doc.modelspace()
    edges: list[bd.Edge] = []
    circle_wires: list[bd.Wire] = []
    for entity in msp:
        dxftype = entity.dxftype()
        try:
            if dxftype == "LINE":
                s = entity.dxf.start
                e = entity.dxf.end
                if math.dist((s.x, s.y), (e.x, e.y)) > 1e-6:
                    edges.append(bd.Edge.make_line((s.x, s.y, 0.0), (e.x, e.y, 0.0)))
            elif dxftype == "LWPOLYLINE":
                pts = [(float(p[0]), float(p[1]), 0.0) for p in entity.get_points("xy")]
                if entity.closed and len(pts) >= 2:
                    pts.append(pts[0])
                for a, b in zip(pts, pts[1:]):
                    if math.dist(a, b) > 1e-6:
                        edges.append(bd.Edge.make_line(a, b))
            elif dxftype == "CIRCLE":
                c = entity.dxf.center
                r = float(entity.dxf.radius)
                if r > 1e-6:
                    circle_wires.append(
                        bd.Wire.make_circle(r, bd.Plane.XY.offset(0.0).shift_origin((c.x, c.y, 0.0)))
                    )
            elif dxftype == "ARC":
                c = entity.dxf.center
                r = float(entity.dxf.radius)
                a0_deg = float(entity.dxf.start_angle)
                a1_deg = float(entity.dxf.end_angle)
                delta_deg = (a1_deg - a0_deg) % 360.0
                if r > 1e-6 and delta_deg > 1e-4:
                    a0 = math.radians(a0_deg)
                    am = math.radians(a0_deg + delta_deg * 0.5)
                    a1 = math.radians(a0_deg + delta_deg)
                    p0 = (c.x + r * math.cos(a0), c.y + r * math.sin(a0), 0.0)
                    pm = (c.x + r * math.cos(am), c.y + r * math.sin(am), 0.0)
                    p1 = (c.x + r * math.cos(a1), c.y + r * math.sin(a1), 0.0)
                    edges.append(bd.Edge.make_three_point_arc(p0, pm, p1))
            elif dxftype in ("SPLINE", "ELLIPSE"):
                pts = [(float(p.x), float(p.y), 0.0) for p in entity.flattening(0.25)]
                for a, b in zip(pts, pts[1:]):
                    if math.dist(a, b) > 1e-6:
                        edges.append(bd.Edge.make_line(a, b))
        except Exception:
            continue

    if not edges and not circle_wires:
        raise ValueError(f"No supported 2D geometry found in DXF: {path.name}")

    closed_wires: list[bd.Wire] = list(circle_wires)
    if edges:
        for w in bd.Wire.combine(edges, tol=1e-3):
            if w.is_closed:
                closed_wires.append(w)

    raw_faces: list[bd.Face] = []
    for w in closed_wires:
        try:
            f = bd.Face(w)
            if abs(float(f.area)) > 1e-6:
                raw_faces.append(f)
        except Exception:
            continue

    if raw_faces:
        # Sort largest-first and subtract strictly contained inner faces as holes (supports islands/nesting).
        raw_faces.sort(key=lambda f: abs(float(f.area)), reverse=True)
        # Compute nesting depth for each face using bbox containment + is_inside check.
        parents: list[int | None] = [None] * len(raw_faces)
        depths: list[int] = [0] * len(raw_faces)
        bboxes = [f.bounding_box() for f in raw_faces]
        for i in range(len(raw_faces)):
            bi = bboxes[i]
            ci = raw_faces[i].center()
            best_parent: int | None = None
            for j in range(i):
                bj = bboxes[j]
                if (
                    bj.min.X <= bi.min.X + 1e-4
                    and bj.max.X >= bi.max.X - 1e-4
                    and bj.min.Y <= bi.min.Y + 1e-4
                    and bj.max.Y >= bi.max.Y - 1e-4
                ):
                    try:
                        if raw_faces[j].is_inside((ci.X, ci.Y, ci.Z)):
                            best_parent = j
                    except Exception:
                        # Fallback to point sampled on boundary when center coincides with a hole.
                        try:
                            sample = raw_faces[i].edges()[0].position_at(0.5)
                            if raw_faces[j].is_inside((sample.X, sample.Y, sample.Z)):
                                best_parent = j
                        except Exception:
                            pass
            if best_parent is not None:
                parents[i] = best_parent
                depths[i] = depths[best_parent] + 1

        # Even-depth faces are outer solids; odd-depth direct children are subtracted as holes.
        solids: list[bd.Shape] = []
        for i, f in enumerate(raw_faces):
            if depths[i] % 2 != 0:
                continue
            outer = f
            for k, p_idx in enumerate(parents):
                if p_idx == i and depths[k] == depths[i] + 1:
                    try:
                        outer = outer - raw_faces[k]
                    except Exception:
                        continue
            try:
                solids.append(bd.extrude(outer, amount=extrude_mm))
            except Exception:
                continue
        if solids:
            shape = solids[0] if len(solids) == 1 else bd.Compound(children=solids)
            return [PartSpec(id=slugify(name), name=name, shape=shape)], [], {}

    # Fallback: build thin rectangle around extents if open wireframe
    comp = bd.Compound(children=edges)
    bb = comp.bounding_box()
    w = max(float(bb.max.X - bb.min.X), 1.0)
    h = max(float(bb.max.Y - bb.min.Y), 1.0)
    box = bd.Pos(bb.min.X + w * 0.5, bb.min.Y + h * 0.5, extrude_mm * 0.5) * bd.Box(w, h, extrude_mm)
    return [PartSpec(id=slugify(name), name=name, shape=box)], [], {}


def _import_svg(path: Path, name: str, extrude_mm: float = 3.0) -> tuple[list[PartSpec], list[dict[str, Any]], dict[str, trimesh.Trimesh]]:
    shapes = bd.import_svg(str(path))
    faces: list[bd.Face] = []
    for s in shapes:
        if hasattr(s, "faces") and s.faces():
            faces.extend(list(s.faces()))
        elif isinstance(s, bd.Face):
            faces.append(s)
        elif hasattr(s, "is_closed") and s.is_closed:
            try:
                faces.append(bd.Face(s))
            except Exception:
                pass
    if not faces:
        raise ValueError(f"No closed 2D profiles found in SVG: {path.name}")
    solids = [bd.extrude(f, amount=extrude_mm) for f in faces]
    shape = solids[0] if len(solids) == 1 else bd.Compound(children=solids)
    return [PartSpec(id=slugify(name), name=name, shape=shape)], [], {}


def import_cad_file(
    file_path: Path | str,
    name: str | None = None,
    extrude_mm: float = 3.0,
) -> dict[str, Any]:
    """Import .step/.stp/.stl/.3mf/.obj/.dxf/.svg into either PartSpecs (exact B-Rep) or mesh dicts."""
    p = Path(file_path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"File not found: {p}")
    ext = p.suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise ValueError(f"Unsupported extension {ext!r}. Supported: {sorted(SUPPORTED_EXTENSIONS)}")

    model_name = name or p.stem

    if ext in (".step", ".stp"):
        part_specs, parts_data, meshes = _import_step(p, model_name)
    elif ext in (".stl", ".3mf", ".obj"):
        part_specs, parts_data, meshes = _import_mesh_file(p, model_name)
    elif ext == ".dxf":
        part_specs, parts_data, meshes = _import_dxf(p, model_name, extrude_mm=extrude_mm)
    elif ext == ".svg":
        part_specs, parts_data, meshes = _import_svg(p, model_name, extrude_mm=extrude_mm)
    else:
        raise ValueError(f"Unsupported extension {ext!r}")

    return {
        "name": model_name,
        "extension": ext,
        "sourcePath": str(p),
        "partSpecs": part_specs,
        "partsData": parts_data,
        "trimeshes": meshes,
    }


def write_base64_blob_to_file(filename: str, base64_data: str, out_dir: Path) -> Path:
    """Decode a base64-encoded file blob safely to disk inside out_dir."""
    safe_name = Path(filename).name
    ext = Path(safe_name).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise ValueError(f"Unsupported extension {ext!r}. Supported: {sorted(SUPPORTED_EXTENSIONS)}")
    stem = slugify(Path(safe_name).stem)
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = out_dir / f"{stem}{ext}"
    # Strip optional data URL prefix
    raw_b64 = base64_data.split(",", 1)[1] if "," in base64_data and base64_data.strip().startswith("data:") else base64_data
    dest.write_bytes(base64.b64decode(raw_b64))
    return dest
