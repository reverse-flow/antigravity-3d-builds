"""Adapter wrapping earthtojake/text-to-cad `cad` CLI + in-process build123d/OCCT kernel."""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_PART_ID_RE = re.compile(r"[^a-z0-9_-]+")


def _safe_part_id(text: str) -> str:
    s = _PART_ID_RE.sub("_", (text or "part").strip().lower()).strip("_-")
    return s[:64] or "part"

import build123d as bd
import numpy as np
import trimesh
from OCP.BRepCheck import BRepCheck_Analyzer

from .models import (
    BuildOutput,
    JointSpec,
    ParamDef,
    PartSpec,
    get_material_props,
)
from .storage import slugify

# ---------------------------------------------------------------------------
# `cad` CLI wrapper (always with DO_NOT_TRACK=1)
# ---------------------------------------------------------------------------


def _cad_env() -> dict[str, str]:
    env = os.environ.copy()
    env["DO_NOT_TRACK"] = "1"
    return env


def find_cad_cli() -> str | None:
    """Locate the `cad` CLI executable inside the current environment or PATH."""
    import sys

    venv_cad = Path(sys.executable).parent / "cad"
    if venv_cad.is_file():
        return str(venv_cad)
    return shutil.which("cad")


def run_cad_cli(args: list[str], timeout: int = 90) -> subprocess.CompletedProcess[str]:
    cad_bin = find_cad_cli()
    if not cad_bin:
        raise FileNotFoundError("`cad` CLI not found in environment.")
    return subprocess.run(
        [cad_bin, *args],
        env=_cad_env(),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _parse_last_json(stdout: str) -> dict[str, Any] | None:
    for line in reversed(stdout.strip().splitlines()):
        s = line.strip()
        if s.startswith("{") and s.endswith("}"):
            try:
                return json.loads(s)
            except json.JSONDecodeError:
                continue
    return None


def cad_run_script(script_path: Path, args: list[str] | None = None, timeout: int = 90) -> subprocess.CompletedProcess[str]:
    cmd = ["run", str(script_path)]
    if args:
        cmd.extend(args)
    return run_cad_cli(cmd, timeout=timeout)


def cad_model_dfm(step_path: Path, process: str = "printing", material: str | None = None) -> dict[str, Any] | None:
    cmd = ["step", "dfm", str(step_path), "--process", process, "--json"]
    if material:
        cmd.extend(["--material", material])
    try:
        res = run_cad_cli(cmd, timeout=45)
        return _parse_last_json(res.stdout)
    except Exception:
        return None


def cad_model_interference(
    step_path: Path,
    pose: str | None = None,
    sweep: tuple[str, float, float] | None = None,
    min_volume: float = 1e-3,
) -> dict[str, Any] | None:
    cmd = ["step", "interference", str(step_path), "--min-volume", str(min_volume), "--json"]
    if pose:
        cmd.extend(["--pose", pose])
    if sweep:
        cmd.extend(["--sweep", sweep[0], str(sweep[1]), str(sweep[2])])
    try:
        res = run_cad_cli(cmd, timeout=60)
        return _parse_last_json(res.stdout)
    except Exception:
        return None


def cad_model_ranges(step_path: Path, step: float = 1.0, clearance: float = 0.3) -> dict[str, Any] | None:
    cmd = ["step", "ranges", str(step_path), "--step", str(step), "--clearance", str(clearance), "--json"]
    try:
        res = run_cad_cli(cmd, timeout=60)
        return _parse_last_json(res.stdout)
    except Exception:
        return None


def cad_model_export(
    src_path: Path,
    dst_paths: list[Path],
    tolerance: float | None = None,
    angle: float | None = None,
) -> dict[str, Any] | None:
    cmd = ["step", "export", str(src_path), *[str(p) for p in dst_paths], "--json"]
    if tolerance is not None:
        cmd.extend(["--tolerance", str(tolerance)])
    if angle is not None:
        cmd.extend(["--angle", str(angle)])
    try:
        res = run_cad_cli(cmd, timeout=60)
        return _parse_last_json(res.stdout)
    except Exception:
        return None


def cad_model_snapshot(
    src_path: Path,
    out_path: Path,
    camera: str = "iso",
    preview: bool = False,
) -> bool:
    cmd = ["step", "snapshot", str(src_path), str(out_path), "--camera", camera]
    if preview:
        cmd.append("--preview")
    try:
        res = run_cad_cli(cmd, timeout=45)
        return res.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 200
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Sketch -> build123d Face helper
# ---------------------------------------------------------------------------


def sketch_dict_to_face(sketch: dict[str, Any]) -> bd.Face | bd.Compound | None:
    """Convert a 2D SketchRecord dict into a build123d planar Face positioned on its plane."""
    shapes = sketch.get("shapes") or []
    if not shapes:
        return None

    plane_name = str(sketch.get("plane") or "XY").upper()
    plane = {"XY": bd.Plane.XY, "XZ": bd.Plane.XZ, "YZ": bd.Plane.YZ}.get(plane_name, bd.Plane.XY)
    unit_scale = 25.4 if str(sketch.get("unit") or "mm").lower() in ("in", "inch", "inches") else 1.0

    def _to_world(x_mm: float, y_mm: float) -> tuple[float, float, float]:
        pt = plane.from_local_coords((x_mm, y_mm, 0.0))
        return (float(pt.X), float(pt.Y), float(pt.Z))

    faces: list[bd.Face] = []
    open_edges: list[bd.Edge] = []
    with bd.BuildSketch(plane) as sk:
        for item in shapes:
            kind = str(item.get("type") or "").lower()
            if kind in ("rect", "rectangle"):
                x = float(item.get("x", 0.0)) * unit_scale
                y = float(item.get("y", 0.0)) * unit_scale
                w = float(item.get("width", item.get("w", 10.0))) * unit_scale
                h = float(item.get("height", item.get("h", 10.0))) * unit_scale
                with bd.Locations((x + w * 0.5, y + h * 0.5)):
                    bd.Rectangle(max(abs(w), 1e-3), max(abs(h), 1e-3))
            elif kind == "circle":
                cx = float(item.get("cx", item.get("x", 0.0))) * unit_scale
                cy = float(item.get("cy", item.get("y", 0.0))) * unit_scale
                r = float(item.get("r", item.get("radius", 5.0))) * unit_scale
                with bd.Locations((cx, cy)):
                    bd.Circle(max(abs(r), 1e-3))
            elif kind in ("polygon", "polyline"):
                raw_pts = item.get("points") or []
                pts = [(float(p[0]) * unit_scale, float(p[1]) * unit_scale) for p in raw_pts]
                if item.get("closed", True) and len(pts) >= 3:
                    if pts[0] == pts[-1]:
                        pts = pts[:-1]
                    if len(pts) >= 3:
                        bd.Polygon(*pts, align=None)
                elif len(pts) >= 2:
                    for a, b in zip(pts, pts[1:]):
                        if math.dist(a, b) > 1e-6:
                            open_edges.append(bd.Edge.make_line(_to_world(*a), _to_world(*b)))
            elif kind == "line":
                raw_pts = item.get("points") or []
                if len(raw_pts) >= 2:
                    a = (float(raw_pts[0][0]) * unit_scale, float(raw_pts[0][1]) * unit_scale)
                    b = (float(raw_pts[1][0]) * unit_scale, float(raw_pts[1][1]) * unit_scale)
                    if math.dist(a, b) > 1e-6:
                        open_edges.append(bd.Edge.make_line(_to_world(*a), _to_world(*b)))
            elif kind == "arc":
                cx = float(item.get("cx", 0.0)) * unit_scale
                cy = float(item.get("cy", 0.0)) * unit_scale
                r = max(abs(float(item.get("r", item.get("radius", 5.0))) * unit_scale), 1e-3)
                a0_deg = float(item.get("startAngle", 0.0))
                a1_deg = float(item.get("endAngle", 90.0))
                ccw = item.get("ccw")
                if ccw is None:
                    delta = a1_deg - a0_deg
                elif ccw:
                    delta = (a1_deg - a0_deg) % 360.0
                    if delta < 1e-6:
                        delta = 360.0
                else:
                    delta = -((a0_deg - a1_deg) % 360.0)
                    if abs(delta) < 1e-6:
                        delta = -360.0
                if abs(delta) >= 359.9:
                    with bd.Locations((cx, cy)):
                        bd.Circle(r)
                else:
                    a0 = math.radians(a0_deg)
                    am = math.radians(a0_deg + delta * 0.5)
                    a1 = math.radians(a0_deg + delta)
                    p0 = _to_world(cx + r * math.cos(a0), cy + r * math.sin(a0))
                    pm = _to_world(cx + r * math.cos(am), cy + r * math.sin(am))
                    p1 = _to_world(cx + r * math.cos(a1), cy + r * math.sin(a1))
                    open_edges.append(bd.Edge.make_three_point_arc(p0, pm, p1))
    if sk.sketch and sk.sketch.faces():
        faces.extend(list(sk.sketch.faces()))
    if open_edges:
        try:
            wires = bd.Wire.combine(open_edges, tol=1e-3)
            for w in wires:
                if w.is_closed:
                    try:
                        faces.append(bd.Face(w))
                    except Exception:
                        continue
        except Exception:
            pass
    if not faces:
        return None
    if len(faces) == 1:
        return faces[0]
    return bd.Compound(children=faces)


def build_sketch_extrude_code(sketch: dict[str, Any], extrude_mm: float = 10.0) -> str:
    """Generate clean parametric build123d code extruding a saved sketch."""
    name = str(sketch.get("name") or "sketch_1")
    return (
        "import build123d as bd\n"
        "from agy_3d_builds.models import PartSpec, BuildOutput\n\n"
        f"extrude_mm = float(PARAMS.get('extrude_mm', {extrude_mm!r}))\n"
        f"face = load_sketch({name!r})\n"
        "if face is None:\n"
        "    raise ValueError('Sketch produced no closed faces to extrude')\n"
        "solid = bd.extrude(face, amount=extrude_mm)\n"
        "result = BuildOutput(\n"
        f"    parts=[PartSpec(id={slugify(name)!r}, name={name!r}, shape=solid, color='#5B8DB8', material='PLA')],\n"
        f"    description='Extruded from sketch {name}',\n"
        ")\n"
    )


# ---------------------------------------------------------------------------
# In-process build123d script execution
# ---------------------------------------------------------------------------


@dataclass
class BuildExecutionResult:
    parts: list[PartSpec]
    joints: list[JointSpec]
    params: list[dict[str, Any]]
    description: str
    shapes_map: dict[str, Any]
    parts_data: list[dict[str, Any]]
    trimeshes: dict[str, trimesh.Trimesh]
    metrics: dict[str, Any]


def _color_to_hex(col: Any, default: str = "#6E8FA8") -> str:
    if col is None:
        return default
    if isinstance(col, str):
        return col if col.startswith("#") else f"#{col}"
    try:
        tup = tuple(col)
        if len(tup) >= 3:
            vals = [float(x) for x in tup[:3]]
            if max(vals) <= 1.0:
                r, g, b = (int(round(max(0.0, min(1.0, v)) * 255)) for v in vals)
            else:
                r, g, b = (int(round(max(0.0, min(255.0, v)))) for v in vals)
            return f"#{r:02X}{g:02X}{b:02X}"
    except Exception:
        pass
    return default


def _material_to_name(mat: Any, default: str = "PLA") -> str:
    if mat is None:
        return default
    if isinstance(mat, str):
        return mat
    name = getattr(mat, "name", None)
    return str(name) if name else default


def _normalize_shape_output(raw: Any, default_name: str = "part") -> tuple[list[PartSpec], list[JointSpec], list[dict[str, Any]], str]:
    """Convert any supported script return value into (PartSpec[], JointSpec[], params[], description)."""
    if isinstance(raw, BuildOutput):
        params = [p.model_dump() for p in raw.params]
        return list(raw.parts), list(raw.joints), params, raw.description

    if isinstance(raw, PartSpec):
        return [raw], [], [], ""

    if isinstance(raw, dict):
        parts: list[PartSpec] = []
        for idx, (k, v) in enumerate(raw.items()):
            if isinstance(v, PartSpec):
                parts.append(v)
            elif hasattr(v, "wrapped"):
                parts.append(PartSpec(id=slugify(str(k)), name=str(k), shape=v, color=_palette_color(idx)))
        if parts:
            return parts, [], [], ""

    if isinstance(raw, (list, tuple)):
        parts = []
        for idx, item in enumerate(raw):
            if isinstance(item, PartSpec):
                parts.append(item)
            elif hasattr(item, "wrapped"):
                lbl = getattr(item, "label", "") or f"{default_name}_{idx + 1}"
                parts.append(
                    PartSpec(
                        id=_safe_part_id(lbl),
                        name=lbl,
                        shape=item,
                        color=_color_to_hex(getattr(item, "color", None), _palette_color(idx)),
                        material=_material_to_name(getattr(item, "material", None)),
                    )
                )
        if parts:
            return parts, [], [], ""

    # Single build123d Compound / Solid / Shape
    if hasattr(raw, "wrapped"):
        children = list(getattr(raw, "children", None) or [])
        if len(children) > 1:
            parts = []
            for idx, ch in enumerate(children):
                lbl = getattr(ch, "label", "") or f"part_{idx + 1}"
                col = _color_to_hex(getattr(ch, "color", None), _palette_color(idx))
                mat = _material_to_name(getattr(ch, "material", None))
                parts.append(PartSpec(id=_safe_part_id(lbl), name=lbl, shape=ch, color=col, material=mat))
            return parts, [], [], ""

        solids = list(raw.solids()) if hasattr(raw, "solids") else []
        if len(solids) > 1 and isinstance(raw, bd.Compound) and not getattr(raw, "label", ""):
            parts = []
            for idx, s in enumerate(solids):
                lbl = getattr(s, "label", "") or f"part_{idx + 1}"
                parts.append(
                    PartSpec(
                        id=_safe_part_id(lbl),
                        name=lbl,
                        shape=s,
                        color=_color_to_hex(getattr(s, "color", None), _palette_color(idx)),
                        material=_material_to_name(getattr(s, "material", None)),
                    )
                )
            return parts, [], [], ""

        lbl = getattr(raw, "label", "") or default_name
        return (
            [
                PartSpec(
                    id=_safe_part_id(lbl),
                    name=lbl,
                    shape=raw,
                    color=_color_to_hex(getattr(raw, "color", None), "#5B8DB8"),
                    material=_material_to_name(getattr(raw, "material", None)),
                )
            ],
            [],
            [],
            "",
        )

    raise ValueError(f"Unsupported model output type: {type(raw).__name__}")


_PALETTE = [
    "#5B8DB8",
    "#E07A5F",
    "#4C9F70",
    "#D9A441",
    "#7B68A6",
    "#3D9999",
    "#B86B77",
    "#7A8B99",
]


def _palette_color(idx: int) -> str:
    return _PALETTE[idx % len(_PALETTE)]


def _normalize_param_list(raw_params: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    if not raw_params:
        return []
    out: list[dict[str, Any]] = []
    for p in raw_params:
        if isinstance(p, ParamDef):
            out.append(p.model_dump())
        elif isinstance(p, dict) and "name" in p and "value" in p:
            d = dict(p)
            d.setdefault("label", str(d["name"]).replace("_", " ").title())
            d.setdefault("unit", "")
            d.setdefault("part", "")
            out.append(d)
    return out


def execute_model_code(
    code: str,
    params: list[dict[str, Any]] | None = None,
    sketches: list[dict[str, Any]] | None = None,
    project_name: str = "model",
    parts_cache_dir: Path | None = None,
    mesh_tolerance: float | None = None,
    check_interference: bool = True,
    project_dir: Path | None = None,
) -> BuildExecutionResult:
    """Execute a build123d / @cad.model Python script in-process and analyze resulting solids."""
    param_list = _normalize_param_list(params)
    param_values: dict[str, Any] = {p["name"]: p["value"] for p in param_list}
    sketch_map: dict[str, dict[str, Any]] = {
        str(s.get("name", "")): s for s in (sketches or []) if isinstance(s, dict)
    }

    def load_sketch(name: str) -> bd.Face | bd.Compound | None:
        sk = sketch_map.get(name)
        if sk is None:
            for k, v in sketch_map.items():
                if slugify(k) == slugify(name):
                    sk = v
                    break
        if sk is None:
            return None
        return sketch_dict_to_face(sk)

    import cad as cad_mod

    # Intercept @cad.model cleanly so scripts written with earthtojake/text-to-cad syntax work directly
    registered_cad_models: list[Any] = []

    class _CadShim:
        def __getattr__(self, name: str) -> Any:
            return getattr(cad_mod, name)

        def model(self, fn: Any = None, **_kwargs: Any) -> Any:
            def _wrap(f: Any) -> Any:
                registered_cad_models.append(f)
                return f

            if fn is not None and callable(fn):
                return _wrap(fn)
            return _wrap

    ns: dict[str, Any] = {
        "__name__": "__agy_model__",
        "bd": bd,
        "build123d": bd,
        "cad": _CadShim(),
        "PARAMS": param_values,
        "PROJECT_DIR": project_dir,
        "load_sketch": load_sketch,
        "PartSpec": PartSpec,
        "JointSpec": JointSpec,
        "BuildOutput": BuildOutput,
        "ParamDef": ParamDef,
    }

    try:
        compiled = compile(code, "<model.py>", "exec")
        with contextlib.redirect_stdout(sys.stderr):
            exec(compiled, ns)  # noqa: S102
    except Exception as exc:
        tb = traceback.format_exc(limit=8)
        raise RuntimeError(f"Model script failed: {exc}\n{tb}") from exc

    raw_output: Any = None
    for var_name in ("RESULT", "result", "OUTPUT", "output", "MODEL", "model", "ASSEMBLY", "assembly", "PART", "part"):
        if var_name in ns and ns[var_name] is not None and not callable(ns[var_name]):
            raw_output = ns[var_name]
            break

    if raw_output is None and registered_cad_models:
        fn = registered_cad_models[-1]
        import inspect

        sig = inspect.signature(fn)
        if len(sig.parameters) == 0:
            raw_output = fn()
        else:
            raw_output = fn(param_values)

    if raw_output is None:
        for fn_name in ("build_model", "build", "make_model"):
            fn = ns.get(fn_name)
            if callable(fn):
                import inspect

                sig = inspect.signature(fn)
                raw_output = fn() if len(sig.parameters) == 0 else fn(param_values)
                break

    if raw_output is None and "PARTS" in ns and isinstance(ns["PARTS"], (list, dict)):
        raw_output = ns["PARTS"]

    if raw_output is None:
        raise ValueError(
            "Model script did not produce a geometry output. Assign `result = BuildOutput(...)` "
            "or a build123d Shape, define `build(params)`, or decorate a function with `@cad.model`."
        )

    parts, joints, script_params, desc = _normalize_shape_output(raw_output, default_name=project_name)

    # Merge any top-level JOINTS / PARAMS_DEF declared alongside a bare shape
    if not joints and isinstance(ns.get("JOINTS"), list):
        for j in ns["JOINTS"]:
            if isinstance(j, JointSpec):
                joints.append(j)
            elif isinstance(j, dict):
                joints.append(JointSpec(**j))

    if script_params and not param_list:
        param_list = script_params
    elif script_params:
        by_name = {p["name"]: p for p in param_list}
        for sp in script_params:
            if sp["name"] not in by_name:
                param_list.append(sp)

    # Deduplicate part IDs
    used_ids: set[str] = set()
    clean_parts: list[PartSpec] = []
    for idx, ps in enumerate(parts):
        if ps.shape is None:
            continue
        base_id = _safe_part_id(ps.id or ps.name or f"part_{idx + 1}")
        pid = base_id
        n = 2
        while pid in used_ids:
            pid = f"{base_id}_{n}"
            n += 1
        used_ids.add(pid)
        ps_copy = ps.model_copy(update={"id": pid})
        clean_parts.append(ps_copy)

    if not clean_parts:
        raise ValueError("Model script produced zero valid shapes.")

    parts_data, trimeshes, shapes_map, metrics = analyze_parts(
        clean_parts,
        parts_cache_dir=parts_cache_dir,
        mesh_tolerance=mesh_tolerance,
        check_interference=check_interference,
    )

    return BuildExecutionResult(
        parts=clean_parts,
        joints=joints,
        params=param_list,
        description=desc,
        shapes_map=shapes_map,
        parts_data=parts_data,
        trimeshes=trimeshes,
        metrics=metrics,
    )


# ---------------------------------------------------------------------------
# Geometry analysis: validity, volume, CoM, inertia, interference, min-wall, overhang
# ---------------------------------------------------------------------------


def _shape_is_valid(shape: Any) -> bool:
    try:
        if hasattr(shape, "is_valid") and not bool(shape.is_valid):
            return False
        analyzer = BRepCheck_Analyzer(shape.wrapped)
        return bool(analyzer.IsValid())
    except Exception:
        return False


def _tessellate_shape(shape: Any, tolerance: float = 0.15, angular_tol: float = 0.25) -> tuple[dict[str, list[Any]], trimesh.Trimesh]:
    """Tessellate a build123d Shape into indexed mesh dict + trimesh.Trimesh."""
    verts_raw, tris_raw = shape.tessellate(tolerance, angular_tol)
    if not verts_raw or not tris_raw:
        return {"positions": [], "normals": [], "indices": []}, trimesh.Trimesh()

    verts = np.array([[float(v.X), float(v.Y), float(v.Z)] for v in verts_raw], dtype=np.float64)
    tris = np.array([[int(i), int(j), int(k)] for i, j, k in tris_raw], dtype=np.int64)

    # Compute area-weighted vertex normals (preserves sharp CAD edges where tessellate splits verts)
    v0 = verts[tris[:, 0]]
    v1 = verts[tris[:, 1]]
    v2 = verts[tris[:, 2]]
    fn = np.cross(v1 - v0, v2 - v0)
    vn = np.zeros_like(verts)
    np.add.at(vn, tris[:, 0], fn)
    np.add.at(vn, tris[:, 1], fn)
    np.add.at(vn, tris[:, 2], fn)
    lens = np.linalg.norm(vn, axis=1, keepdims=True)
    vn = np.divide(vn, np.maximum(lens, 1e-12))

    # Fix zero-length normals safely
    zero_mask = (lens[:, 0] < 1e-12)
    if zero_mask.any():
        vn[zero_mask] = np.array([0.0, 0.0, 1.0])

    tm = trimesh.Trimesh(vertices=verts, faces=tris, process=True)
    if not tm.is_winding_consistent:
        trimesh.repair.fix_normals(tm)

    mesh_dict = {
        "positions": [round(float(x), 4) for x in verts.reshape(-1)],
        "normals": [round(float(x), 4) for x in vn.reshape(-1)],
        "indices": [int(i) for i in tris.reshape(-1)],
    }
    return mesh_dict, tm


def _compute_overhang_pct(tm: trimesh.Trimesh, angle_deg: float = 45.0) -> float:
    """Percentage of surface area overhanging > angle_deg from vertical (excluding build-plate bottom)."""
    if tm.is_empty or len(tm.faces) == 0:
        return 0.0
    areas = tm.area_faces
    total_area = float(areas.sum())
    if total_area <= 1e-9:
        return 0.0
    normals = tm.face_normals
    z_min = float(tm.bounds[0][2])
    centroids_z = tm.triangles_center[:, 2]
    threshold = -math.sin(math.radians(angle_deg))
    mask = (normals[:, 2] < threshold) & (centroids_z > z_min + 0.25)
    return round(float(areas[mask].sum() / total_area * 100.0), 2)


def _ray_mesh_min_distances(
    origins: np.ndarray,
    dirs: np.ndarray,
    tris: np.ndarray,
    face_normals: np.ndarray,
    max_dist: float,
) -> np.ndarray:
    """Pure NumPy Möller-Trumbore ray-triangle intersector returning nearest exit distance per ray."""
    v0 = tris[:, 0, :]  # (T, 3)
    e1 = tris[:, 1, :] - v0
    e2 = tris[:, 2, :] - v0
    out: list[float] = []
    eps = 1e-7

    # Process rays in small chunks to cap memory usage
    for i in range(len(origins)):
        o = origins[i]
        d = dirs[i]
        h = np.cross(d, e2)
        a = np.einsum("ij,ij->i", e1, h)
        valid = np.abs(a) > eps
        if not valid.any():
            continue
        f = np.zeros_like(a)
        f[valid] = 1.0 / a[valid]
        s = o - v0
        u = f * np.einsum("ij,ij->i", s, h)
        valid &= (u >= 0.0) & (u <= 1.0)
        if not valid.any():
            continue
        q = np.cross(s, e1)
        v = f * (q @ d)
        valid &= (v >= 0.0) & (u + v <= 1.0)
        if not valid.any():
            continue
        t = f * np.einsum("ij,ij->i", e2, q)
        # Only keep hits moving along the outward normal of the struck wall (leaving the solid)
        outward = (face_normals @ d) > 0.15
        valid &= outward & (t > 0.12) & (t < max_dist)
        if valid.any():
            out.append(float(t[valid].min()))

    return np.asarray(out, dtype=np.float64)


def _estimate_min_wall_mm(tm: trimesh.Trimesh, n_samples: int = 240) -> float | None:
    """Estimate minimum wall thickness via inward raycasts from sampled face centroids (no rtree required)."""
    if tm.is_empty or len(tm.faces) < 4:
        return None
    try:
        tris = np.asarray(tm.triangles, dtype=np.float64)
        normals = np.asarray(tm.face_normals, dtype=np.float64)
        centers = np.asarray(tm.triangles_center, dtype=np.float64)
        areas = np.asarray(tm.area_faces, dtype=np.float64)

        # Skip ultra-tiny sliver triangles when choosing ray origins
        area_thresh = max(float(areas.max()) * 1e-4, 1e-6)
        cand = np.nonzero(areas >= area_thresh)[0]
        if len(cand) == 0:
            cand = np.arange(len(tm.faces))
        step = max(1, len(cand) // n_samples)
        idxs = cand[::step][:n_samples]

        eps = 0.02
        origins = centers[idxs] - normals[idxs] * eps
        dirs = -normals[idxs]
        max_dist = float(tm.extents.max()) * 1.05

        if len(tris) <= 15000:
            dists = _ray_mesh_min_distances(origins, dirs, tris, normals, max_dist) + eps
        else:
            # Fallback to trimesh.ray if rtree happens to be installed
            locs, ray_idx, _ = tm.ray.intersects_location(
                ray_origins=origins, ray_directions=dirs, multiple_hits=False
            )
            if len(locs) == 0:
                return None
            dists = np.linalg.norm(locs - origins[ray_idx], axis=1) + eps

        valid = dists[(dists > 0.15) & (dists < max_dist)]
        if len(valid) == 0:
            return None
        # 5th percentile avoids sharp chamfer/fillet corner noise while catching thin walls accurately
        return round(float(np.percentile(valid, 5)), 3)
    except Exception:
        return None


def _bbox_dict(shape: Any) -> dict[str, list[float]]:
    bb = shape.bounding_box()
    mn = [round(float(bb.min.X), 4), round(float(bb.min.Y), 4), round(float(bb.min.Z), 4)]
    mx = [round(float(bb.max.X), 4), round(float(bb.max.Y), 4), round(float(bb.max.Z), 4)]
    sz = [round(mx[i] - mn[i], 4) for i in range(3)]
    return {"min": mn, "max": mx, "size": sz}


def _bboxes_overlap(a: dict[str, list[float]], b: dict[str, list[float]], tol: float = 1e-3) -> bool:
    for i in range(3):
        if a["max"][i] <= b["min"][i] + tol or b["max"][i] <= a["min"][i] + tol:
            return False
    return True


def _shape_volume(obj: Any) -> float:
    if obj is None:
        return 0.0
    if isinstance(obj, (list, tuple)):
        return sum(_shape_volume(x) for x in obj)
    try:
        solids = obj.solids() if hasattr(obj, "solids") else []
        if not solids:
            return 0.0
        return float(sum(max(0.0, float(s.volume)) for s in solids))
    except Exception:
        try:
            return float(max(0.0, float(obj.volume)))
        except Exception:
            return 0.0


def check_pair_interference(shape_a: Any, shape_b: Any, min_volume_mm3: float = 1e-3) -> float:
    """Return exact B-Rep intersection volume in mm^3 between two shapes (0 if below min_volume_mm3)."""
    try:
        inter = shape_a.intersect(shape_b)
        vol = _shape_volume(inter)
        return round(vol, 5) if vol > min_volume_mm3 else 0.0
    except Exception:
        return 0.0


def check_swept_interference(
    shapes_map: dict[str, Any],
    moving_part_id: str,
    static_part_ids: list[str],
    axis_origin: tuple[float, float, float],
    axis_dir: tuple[float, float, float],
    angles_deg: list[float],
    min_volume_mm3: float = 1e-3,
) -> list[dict[str, Any]]:
    """Rotate `moving_part_id` around an axis through `angles_deg` and return any B-Rep collisions."""
    moving = shapes_map[moving_part_id]
    axis = bd.Axis(origin=axis_origin, direction=axis_dir)
    hits: list[dict[str, Any]] = []
    for ang in angles_deg:
        posed = moving.rotate(axis, float(ang))
        bb_p = _bbox_dict(posed)
        for sid in static_part_ids:
            other = shapes_map[sid]
            if not _bboxes_overlap(bb_p, _bbox_dict(other)):
                continue
            vol = check_pair_interference(posed, other, min_volume_mm3=min_volume_mm3)
            if vol > min_volume_mm3:
                hits.append({"angleDeg": float(ang), "partA": moving_part_id, "partB": sid, "volumeMm3": vol})
    return hits


def analyze_parts(
    parts: list[PartSpec],
    parts_cache_dir: Path | None = None,
    mesh_tolerance: float | None = None,
    check_interference: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, trimesh.Trimesh], dict[str, Any], dict[str, Any]]:
    """Analyze PartSpec list for validity, mass properties, meshes, interference, min wall, and overhangs."""
    parts_data: list[dict[str, Any]] = []
    trimeshes: dict[str, trimesh.Trimesh] = {}
    shapes_map: dict[str, Any] = {}
    warnings: list[str] = []
    all_valid = True
    wall_estimates: list[float] = []
    weighted_overhang = 0.0
    total_area = 0.0

    if parts_cache_dir is not None:
        parts_cache_dir.mkdir(parents=True, exist_ok=True)

    for idx, ps in enumerate(parts):
        pid = str(ps.id or _safe_part_id(ps.name or f"part_{idx + 1}"))
        shape = ps.shape
        shapes_map[pid] = shape

        is_valid = _shape_is_valid(shape)
        if not is_valid:
            all_valid = False
            warnings.append(f"Part '{ps.name}' failed B-Rep validity check.")

        bb = _bbox_dict(shape)
        diag = math.sqrt(sum(s * s for s in bb["size"]))
        tol = mesh_tolerance if mesh_tolerance is not None else max(0.05, min(0.35, diag * 0.0025))
        mesh_dict, tm = _tessellate_shape(shape, tolerance=tol, angular_tol=0.25)
        trimeshes[pid] = tm

        if not tm.is_empty and not tm.is_watertight:
            warnings.append(f"Part '{ps.name}' mesh is not watertight.")

        vol = _shape_volume(shape)
        mat_props = get_material_props(ps.material)
        density = float(mat_props["densityGCm3"])
        mass_g = vol * density / 1000.0  # mm^3 * g/cm^3 / 1000 = g

        try:
            c = shape.center()
            com = [round(float(c.X), 4), round(float(c.Y), 4), round(float(c.Z), 4)]
        except Exception:
            com = [round(0.5 * (bb["min"][i] + bb["max"][i]), 4) for i in range(3)]

        inertia: list[float] | None = None
        try:
            mat_i = shape.matrix_of_inertia
            # Diagonal moments in g*mm^2
            inertia = [
                round(float(mat_i[0][0]) * density / 1000.0, 4),
                round(float(mat_i[1][1]) * density / 1000.0, 4),
                round(float(mat_i[2][2]) * density / 1000.0, 4),
            ]
        except Exception:
            inertia = None

        ov = _compute_overhang_pct(tm, angle_deg=45.0)
        area = float(tm.area) if not tm.is_empty else 0.0
        weighted_overhang += ov * area
        total_area += area

        mw = _estimate_min_wall_mm(tm)
        if mw is not None:
            wall_estimates.append(mw)
            if mw < 0.8:
                warnings.append(f"Part '{ps.name}' has thin wall estimate ({mw:.2f} mm < 0.8 mm).")

        step_path_str: str | None = None
        stl_path_str: str | None = None
        if parts_cache_dir is not None:
            sp = parts_cache_dir / f"{pid}.step"
            lp = parts_cache_dir / f"{pid}.stl"
            try:
                from .exporters import silence_occt_messenger

                with silence_occt_messenger():
                    bd.export_step(shape, str(sp))
                step_path_str = str(sp)
            except Exception as exc:
                warnings.append(f"STEP cache export failed for '{ps.name}': {exc}")
            try:
                if not tm.is_empty:
                    tm.export(str(lp), file_type="stl")
                else:
                    bd.export_stl(shape, str(lp))
                stl_path_str = str(lp)
            except Exception as exc:
                warnings.append(f"STL cache export failed for '{ps.name}': {exc}")

        parts_data.append(
            {
                "id": pid,
                "name": ps.name,
                "color": _color_to_hex(ps.color, str(mat_props.get("color", "#6E8FA8"))),
                "material": ps.material,
                "visible": bool(ps.visible),
                "fixed": bool(ps.fixed),
                "bbox": bb,
                "volumeMm3": round(vol, 4),
                "massG": round(mass_g, 4),
                "com": com,
                "inertia": inertia,
                "overhangPct": ov,
                "watertight": bool(tm.is_watertight) if not tm.is_empty else False,
                "stepPath": step_path_str,
                "stlPath": stl_path_str,
                "mesh": mesh_dict,
            }
        )

    interferences: list[dict[str, Any]] = []
    if check_interference and len(parts_data) > 1:
        for i in range(len(parts_data)):
            for j in range(i + 1, len(parts_data)):
                pa = parts_data[i]
                pb = parts_data[j]
                if not _bboxes_overlap(pa["bbox"], pb["bbox"]):
                    continue
                vol_int = check_pair_interference(shapes_map[pa["id"]], shapes_map[pb["id"]], min_volume_mm3=1e-3)
                if vol_int > 1e-3:
                    interferences.append(
                        {
                            "partA": pa["id"],
                            "partB": pb["id"],
                            "volumeMm3": vol_int,
                        }
                    )
                    warnings.append(
                        f"Interference between '{pa['name']}' and '{pb['name']}': {vol_int:.3f} mm³."
                    )

    avg_overhang = round(weighted_overhang / total_area, 2) if total_area > 1e-9 else 0.0
    min_wall = round(min(wall_estimates), 3) if wall_estimates else None

    metrics = {
        "validSolids": all_valid,
        "interferenceCount": len(interferences),
        "interferences": interferences,
        "minWallMm": min_wall,
        "overhangPct": avg_overhang,
        "warnings": warnings,
    }
    return parts_data, trimeshes, shapes_map, metrics


def trimesh_to_mesh_dict(tm: trimesh.Trimesh) -> dict[str, list[Any]]:
    """Convert a trimesh.Trimesh to compact MeshData dict with flat positions/normals/indices."""
    if tm.is_empty or len(tm.faces) == 0:
        return {"positions": [], "normals": [], "indices": []}
    verts = np.asarray(tm.vertices, dtype=np.float64)
    faces = np.asarray(tm.faces, dtype=np.int64)
    vn = np.asarray(tm.vertex_normals, dtype=np.float64)
    return {
        "positions": [round(float(x), 4) for x in verts.reshape(-1)],
        "normals": [round(float(x), 4) for x in vn.reshape(-1)],
        "indices": [int(i) for i in faces.reshape(-1)],
    }


def export_obj_text(parts_data: list[dict[str, Any]]) -> str:
    """Serialize active parts into Wavefront OBJ text."""
    lines: list[str] = ["# Exported by Antigravity 3D Builds"]
    v_offset = 1
    for p in parts_data:
        if not p.get("visible", True):
            continue
        mesh = p.get("mesh") or {}
        pos = mesh.get("positions") or []
        idx = mesh.get("indices") or []
        if not pos or not idx:
            continue
        lines.append(f"o {slugify(p.get('name') or p.get('id') or 'part')}")
        for i in range(0, len(pos), 3):
            lines.append(f"v {pos[i]:.4f} {pos[i+1]:.4f} {pos[i+2]:.4f}")
        for i in range(0, len(idx), 3):
            lines.append(f"f {idx[i]+v_offset} {idx[i+1]+v_offset} {idx[i+2]+v_offset}")
        v_offset += len(pos) // 3
    return "\n".join(lines) + "\n"
