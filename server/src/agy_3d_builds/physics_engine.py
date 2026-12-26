"""Physics scene builder (cannon-es hulls/joints) and MuJoCo rigid-body simulator."""

from __future__ import annotations

import math
import os
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import numpy as np
import trimesh

# Note on quaternion conventions:
#   - MuJoCo stores quaternions internally as [w, x, y, z].
#   - Three.js and the 3D Builds wire contract use [x, y, z, w].
#   - All exported frame poses convert MuJoCo [w, x, y, z] -> [x, y, z, w].

_MATERIAL_DENSITY_G_CM3: dict[str, float] = {
    "pla": 1.24,
    "petg": 1.27,
    "abs": 1.04,
    "asa": 1.07,
    "nylon": 1.14,
    "pa12": 1.14,
    "tpu": 1.21,
    "pc": 1.20,
    "aluminum": 2.70,
    "al6061": 2.70,
    "steel": 7.85,
    "stainless": 8.00,
    "brass": 8.50,
    "plywood": 0.60,
    "birch": 0.68,
    "pine": 0.50,
    "oak": 0.72,
    "cardboard": 0.28,
}

_JOINT_TYPE_MAP: dict[str, str] = {
    "hinge": "hinge",
    "revolute": "hinge",
    "slider": "slider",
    "prismatic": "slider",
    "slide": "slider",
    "gear": "gear",
    "fixed": "fixed",
    "weld": "fixed",
    "ball": "ball",
    "spherical": "ball",
    "free": "free",
}


def _mj_quat_to_xyzw(q_wxyz: np.ndarray | list[float]) -> list[float]:
    """Convert MuJoCo quaternion [w, x, y, z] to normalized Three.js [x, y, z, w]."""
    w, x, y, z = float(q_wxyz[0]), float(q_wxyz[1]), float(q_wxyz[2]), float(q_wxyz[3])
    n = math.sqrt(w * w + x * x + y * y + z * z)
    if n < 1e-12:
        return [0.0, 0.0, 0.0, 1.0]
    return [round(x / n, 6), round(y / n, 6), round(z / n, 6), round(w / n, 6)]


def _density_g_cm3(material: str | None) -> float:
    mat = (material or "PLA").lower().replace("-", "").replace(" ", "")
    for key, val in _MATERIAL_DENSITY_G_CM3.items():
        if key in mat:
            return val
    return 1.24


def _decimate_convex_hull(vertices_mm: np.ndarray, max_verts: int = 64) -> dict[str, Any]:
    """Build a compact convex hull (vertices in mm, triangle face indices) for cannon-es."""
    if len(vertices_mm) < 4:
        return {"vertices": [], "faces": []}
    try:
        pc = trimesh.points.PointCloud(vertices_mm)
        hull = pc.convex_hull
        verts = np.asarray(hull.vertices, dtype=float)
        faces = np.asarray(hull.faces, dtype=int)
        if len(verts) > max_verts:
            # Uniformly stride-sample vertices and rebuild hull so topology stays closed and valid.
            rng = np.random.default_rng(42)
            # Keep extreme vertices along cardinal axes + random sample.
            keep: set[int] = set()
            for ax in range(3):
                keep.add(int(np.argmin(verts[:, ax])))
                keep.add(int(np.argmax(verts[:, ax])))
            remaining = [i for i in range(len(verts)) if i not in keep]
            need = max(0, max_verts - len(keep))
            if need and remaining:
                chosen = rng.choice(remaining, size=min(need, len(remaining)), replace=False)
                keep.update(int(i) for i in chosen)
            sampled = verts[sorted(keep)]
            hull = trimesh.points.PointCloud(sampled).convex_hull
            verts = np.asarray(hull.vertices, dtype=float)
            faces = np.asarray(hull.faces, dtype=int)
        return {
            "vertices": [[round(float(v[0]), 3), round(float(v[1]), 3), round(float(v[2]), 3)] for v in verts],
            "faces": [[int(f[0]), int(f[1]), int(f[2])] for f in faces],
        }
    except Exception:
        vmin = np.min(vertices_mm, axis=0)
        vmax = np.max(vertices_mm, axis=0)
        x0, y0, z0 = [float(v) for v in vmin]
        x1, y1, z1 = [float(v) for v in vmax]
        box_v = [
            [x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
            [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1],
        ]
        box_f = [
            [0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7],
            [0, 1, 5], [0, 5, 4], [2, 3, 7], [2, 7, 6],
            [0, 4, 7], [0, 7, 3], [1, 2, 6], [1, 6, 5],
        ]
        return {"vertices": box_v, "faces": box_f}


def _extract_part_verts(part: dict[str, Any]) -> np.ndarray:
    mesh_dict = part.get("mesh") or {}
    pos = mesh_dict.get("positions")
    if pos and len(pos) >= 12:
        return np.asarray(pos, dtype=float).reshape(-1, 3)
    bbox = part.get("bbox") or {}
    bmin = bbox.get("min") or [0.0, 0.0, 0.0]
    bmax = bbox.get("max") or [10.0, 10.0, 10.0]
    x0, y0, z0 = [float(v) for v in bmin]
    x1, y1, z1 = [float(v) for v in bmax]
    return np.array(
        [
            [x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
            [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1],
        ],
        dtype=float,
    )


def _normalize_joint(joint: dict[str, Any], index: int) -> dict[str, Any]:
    raw_type = str(joint.get("type") or "fixed").strip().lower()
    canonical = _JOINT_TYPE_MAP.get(raw_type, "fixed")
    axis = np.asarray(joint.get("axis") or [0.0, 0.0, 1.0], dtype=float)
    norm = float(np.linalg.norm(axis))
    if norm > 1e-9:
        axis = axis / norm
    else:
        axis = np.array([0.0, 0.0, 1.0])
    anchor = [float(v) for v in (joint.get("anchor") or [0.0, 0.0, 0.0])]
    limits = joint.get("limits")
    norm_limits = [float(limits[0]), float(limits[1])] if isinstance(limits, (list, tuple)) and len(limits) == 2 else None
    out: dict[str, Any] = {
        "name": str(joint.get("name") or f"joint_{index}"),
        "type": canonical,
        "parent": str(joint.get("parent") or "world"),
        "child": str(joint.get("child") or ""),
        "anchor": anchor,
        "axis": [round(float(axis[0]), 6), round(float(axis[1]), 6), round(float(axis[2]), 6)],
        "limits": norm_limits,
        "damping": float(joint.get("damping", 0.05)),
        "stiffness": float(joint.get("stiffness", 0.0)),
    }
    if canonical == "gear" or "ratio" in joint:
        out["ratio"] = float(joint.get("ratio", -1.0))
    if joint.get("jointA"):
        out["jointA"] = str(joint["jointA"])
    if joint.get("jointB"):
        out["jointB"] = str(joint["jointB"])
    return out


def _part_mass_kg(part: dict[str, Any], bbox_size_mm: list[float]) -> float:
    mass_g = part.get("massG")
    if mass_g is not None and float(mass_g) > 1e-6:
        return float(mass_g) / 1000.0
    vol_mm3 = float(part.get("volumeMm3") or 0.0)
    if vol_mm3 <= 1e-6:
        vol_mm3 = max(bbox_size_mm[0] * bbox_size_mm[1] * bbox_size_mm[2] * 0.5, 100.0)
    density = _density_g_cm3(part.get("material"))
    return max((vol_mm3 / 1000.0) * density / 1000.0, 1e-4)


def build_physics_scene(
    parts_data: list[dict],
    joints: list[dict] | None = None,
) -> dict:
    """Build browser-ready ``cannon-es`` rigid-body and joint descriptions.

    Returns ``{bodies: [...], joints: [...]}`` with decimated convex hulls, bboxes,
    masses (kg and g), centers of mass (mm), colors, and normalized joint definitions.
    """
    bodies: list[dict[str, Any]] = []
    for part in parts_data:
        if part.get("visible") is False:
            continue
        pid = str(part.get("id") or part.get("name") or "part")
        verts = _extract_part_verts(part)
        vmin = np.min(verts, axis=0)
        vmax = np.max(verts, axis=0)
        vsize = vmax - vmin
        bbox = {
            "min": [round(float(vmin[i]), 3) for i in range(3)],
            "max": [round(float(vmax[i]), 3) for i in range(3)],
            "size": [round(float(vsize[i]), 3) for i in range(3)],
        }
        com_raw = part.get("com")
        if com_raw and len(com_raw) == 3:
            com = [round(float(com_raw[i]), 3) for i in range(3)]
        else:
            com = [round(float((vmin[i] + vmax[i]) * 0.5), 3) for i in range(3)]
        mass_kg = _part_mass_kg(part, bbox["size"])
        hull = _decimate_convex_hull(verts, max_verts=64)

        # Estimate box-equivalent principal inertia in kg·m^2 for fallback consumers.
        sx, sy, sz = max(vsize[0] * 1e-3, 1e-4), max(vsize[1] * 1e-3, 1e-4), max(vsize[2] * 1e-3, 1e-4)
        ixx = mass_kg * (sy * sy + sz * sz) / 12.0
        iyy = mass_kg * (sx * sx + sz * sz) / 12.0
        izz = mass_kg * (sx * sx + sy * sy) / 12.0

        bodies.append(
            {
                "partId": pid,
                "name": str(part.get("name") or pid),
                "color": str(part.get("color") or "#6E8FA8"),
                "material": str(part.get("material") or "PLA"),
                "fixed": bool(part.get("fixed", False)),
                "mass": round(mass_kg, 6),
                "massKg": round(mass_kg, 6),
                "massG": round(mass_kg * 1000.0, 3),
                "com": com,
                "inertia": [round(ixx, 9), round(iyy, 9), round(izz, 9)],
                "bbox": bbox,
                "hull": hull,
            }
        )

    norm_joints = [_normalize_joint(j, i) for i, j in enumerate(joints or [])]
    return {"bodies": bodies, "joints": norm_joints}


def _compute_mesh_inertia_si(
    stl_path: Path | None,
    fallback_mass_kg: float,
    fallback_bbox_size_mm: list[float],
    fallback_com_mm: list[float],
) -> tuple[float, np.ndarray, np.ndarray]:
    """Return (mass_kg, com_m, diag_inertia_kg_m2) safely bounded for MuJoCo."""
    com_m = np.asarray(fallback_com_mm, dtype=float) * 0.001
    mass_kg = max(float(fallback_mass_kg), 1e-4)
    size_m = np.maximum(np.asarray(fallback_bbox_size_mm, dtype=float) * 0.001, 1e-3)
    diag = np.array(
        [
            mass_kg * (size_m[1] ** 2 + size_m[2] ** 2) / 12.0,
            mass_kg * (size_m[0] ** 2 + size_m[2] ** 2) / 12.0,
            mass_kg * (size_m[0] ** 2 + size_m[1] ** 2) / 12.0,
        ],
        dtype=float,
    )

    if stl_path and stl_path.exists():
        try:
            tm = trimesh.load(str(stl_path), force="mesh")
            if isinstance(tm, trimesh.Trimesh) and len(tm.vertices) > 0:
                tm_m = tm.copy()
                tm_m.apply_scale(0.001)
                if tm_m.is_watertight and abs(tm_m.volume) > 1e-12:
                    density = mass_kg / abs(tm_m.volume)
                    tm_m.density = density
                    com_m = np.asarray(tm_m.center_mass, dtype=float)
                    it = np.asarray(tm_m.moment_inertia, dtype=float)
                    eigvals = np.linalg.eigvalsh(it)
                    if np.all(np.isfinite(eigvals)) and np.min(eigvals) > 1e-9:
                        diag = np.maximum(np.diag(it), 1e-7)
                else:
                    com_m = np.asarray(tm_m.centroid, dtype=float)
        except Exception:
            pass

    diag = np.maximum(diag, 1e-7)
    return mass_kg, com_m, diag


def _fmt_vec(vec: list[float] | np.ndarray) -> str:
    return " ".join(f"{float(v):.6g}" for v in vec)


def _safe_name(raw: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in raw)
    return cleaned or "part"


def _resolve_body_match(ref: str, name_to_id: dict[str, str], body_ids: set[str]) -> str | None:
    if ref in body_ids:
        return ref
    if ref in name_to_id:
        return name_to_id[ref]
    low = ref.strip().lower()
    for bid in body_ids:
        if bid.lower() == low:
            return bid
    for name, bid in name_to_id.items():
        if name.lower() == low:
            return bid
    return None


def run_mujoco_simulation(
    parts_data: list[dict],
    joints: list[dict] | None,
    stl_paths: dict[str, Path],
    duration_s: float = 2.0,
    impulse: dict | None = None,
    crank_rpm: float = 0.0,
    gravity: list[float] | None = None,
) -> dict:
    """Compile an MJCF XML scene from exported part STLs and run MuJoCo rigid-body simulation.

    Quaternions returned in ``mujocoFrames`` are converted from MuJoCo's internal
    ``[w, x, y, z]`` ordering to Three.js ``[x, y, z, w]`` ordering.
    Positions in ``mujocoFrames`` are rigid-body translations in **millimeters**
    applied to each part's original world-space CAD mesh.
    """
    import mujoco  # Imported lazily so pure scene-building works even if MuJoCo is unused.

    warnings: list[str] = []
    scene = build_physics_scene(parts_data, joints)
    bodies = scene["bodies"]
    norm_joints = scene["joints"]
    fps = 30.0
    duration_s = max(0.1, min(float(duration_s), 30.0))

    if not bodies:
        return {
            "fps": fps,
            "durationS": duration_s,
            "bodies": [],
            "joints": norm_joints,
            "mujocoFrames": [],
            "warnings": ["No visible bodies available for MuJoCo simulation."],
        }

    grav = gravity if gravity and len(gravity) == 3 else [0.0, 0.0, -9.81]
    body_map = {b["partId"]: b for b in bodies}
    body_ids = set(body_map.keys())
    name_to_id = {b["name"]: b["partId"] for b in bodies}

    # Precompute SI mass properties and STL validity per body.
    si_props: dict[str, dict[str, Any]] = {}
    global_min_z_m = float("inf")
    for b in bodies:
        pid = b["partId"]
        raw_stl = stl_paths.get(pid) or stl_paths.get(b["name"])
        stl_p = Path(raw_stl) if raw_stl is not None else None
        if stl_p is not None and not stl_p.exists():
            warnings.append(f"STL not found for '{pid}' at {stl_p}; using box geometry fallback.")
            stl_p = None
        mass_kg, com_m, diag = _compute_mesh_inertia_si(
            stl_p,
            b["massKg"],
            b["bbox"]["size"],
            b["com"],
        )
        si_props[pid] = {
            "mass": mass_kg,
            "com_m": com_m,
            "diag": diag,
            "stl": stl_p,
            "mj_name": f"body_{_safe_name(pid)}",
            "mesh_name": f"mesh_{_safe_name(pid)}",
        }
        global_min_z_m = min(global_min_z_m, float(b["bbox"]["min"][2]) * 0.001)

    if not math.isfinite(global_min_z_m):
        global_min_z_m = 0.0

    # Build kinematic tree from joints (avoiding cycles; extra links become equality constraints).
    parent_of: dict[str, str] = {}
    joint_for_child: dict[str, dict[str, Any]] = {}
    gear_constraints: list[dict[str, Any]] = []
    weld_constraints: list[dict[str, Any]] = []

    def _creates_cycle(parent_id: str, child_id: str) -> bool:
        cur = parent_id
        seen: set[str] = set()
        while cur and cur != "world" and cur not in seen:
            if cur == child_id:
                return True
            seen.add(cur)
            cur = parent_of.get(cur, "world")
        return False

    for j in norm_joints:
        jtype = j["type"]
        if jtype == "gear":
            # Gear links can reference two bodies (each gets its own hinge if absent) or two joints.
            gear_constraints.append(j)
            continue

        child_id = _resolve_body_match(j["child"], name_to_id, body_ids)
        if not child_id:
            warnings.append(f"Joint '{j['name']}' references unknown child '{j['child']}'.")
            continue
        raw_parent = j["parent"]
        if raw_parent.strip().lower() == "world":
            parent_id = "world"
        else:
            parent_id = _resolve_body_match(raw_parent, name_to_id, body_ids) or "world"

        if child_id in parent_of or _creates_cycle(parent_id, child_id):
            if jtype == "fixed":
                weld_constraints.append({"body1": parent_id, "body2": child_id, "name": j["name"]})
            else:
                warnings.append(f"Skipping redundant/cyclic joint '{j['name']}' on '{child_id}'.")
            continue

        parent_of[child_id] = parent_id
        joint_for_child[child_id] = j

    # Ensure gear-referenced bodies have hinge joints if they aren't already attached.
    for g in gear_constraints:
        child_id = _resolve_body_match(g["child"], name_to_id, body_ids)
        parent_id = _resolve_body_match(g["parent"], name_to_id, body_ids)
        if child_id and child_id not in parent_of and not g.get("jointA"):
            parent_of[child_id] = "world"
            joint_for_child[child_id] = {
                "name": f"{g['name']}_child_hinge",
                "type": "hinge",
                "parent": "world",
                "child": child_id,
                "anchor": body_map[child_id]["com"],
                "axis": g["axis"],
                "limits": None,
                "damping": g["damping"],
                "stiffness": 0.0,
            }
        if parent_id and parent_id != "world" and parent_id not in parent_of and not g.get("jointB"):
            parent_of[parent_id] = "world"
            joint_for_child[parent_id] = {
                "name": f"{g['name']}_parent_hinge",
                "type": "hinge",
                "parent": "world",
                "child": parent_id,
                "anchor": body_map[parent_id]["com"],
                "axis": g["axis"],
                "limits": None,
                "damping": g["damping"],
                "stiffness": 0.0,
            }

    # Build children adjacency list.
    children_of: dict[str, list[str]] = {"world": []}
    for bid in body_map:
        children_of[bid] = []
    for bid in body_map:
        p = parent_of.get(bid, "world")
        children_of.setdefault(p, []).append(bid)

    has_articulation = any(
        b["fixed"] or (bid in joint_for_child and joint_for_child[bid]["type"] != "free")
        for bid, b in body_map.items()
    )
    # Place floor slightly below parts on pure free-drop tests so gravity drop produces clear motion.
    if has_articulation:
        floor_z_m = min(0.0, global_min_z_m - 0.002)
    else:
        floor_z_m = 0.0 if global_min_z_m > 0.01 else (global_min_z_m - 0.06)

    # Assemble MJCF XML document.
    mj = ET.Element("mujoco", model="agy_3d_builds_sim")
    ET.SubElement(
        mj,
        "compiler",
        angle="degree",
        coordinate="local",
        inertiafromgeom="false",
        autolimits="true",
    )
    dt = 0.002
    ET.SubElement(
        mj,
        "option",
        timestep=f"{dt}",
        gravity=_fmt_vec(grav),
        integrator="implicitfast",
    )

    asset = ET.SubElement(mj, "asset")
    for pid, props in si_props.items():
        if props["stl"] is not None:
            ET.SubElement(
                asset,
                "mesh",
                name=props["mesh_name"],
                file=str(props["stl"].resolve()),
                scale="0.001 0.001 0.001",
            )

    worldbody = ET.SubElement(mj, "worldbody")
    ET.SubElement(
        worldbody,
        "geom",
        name="floor",
        type="plane",
        pos=f"0 0 {floor_z_m:.6f}",
        size="5 5 0.05",
        friction="0.8 0.005 0.0001",
        rgba="0.85 0.87 0.90 1",
    )

    created_joint_names: dict[str, str] = {}  # partId -> MJCF joint name
    hinge_joints: list[str] = []

    def _emit_body(parent_el: ET.Element, pid: str, parent_com_m: np.ndarray) -> None:
        b = body_map[pid]
        props = si_props[pid]
        com_m = props["com_m"]
        rel_pos = com_m - parent_com_m
        body_el = ET.SubElement(parent_el, "body", name=props["mj_name"], pos=_fmt_vec(rel_pos))

        ET.SubElement(
            body_el,
            "inertial",
            pos="0 0 0",
            mass=f"{props['mass']:.6g}",
            diaginertia=_fmt_vec(props["diag"]),
        )

        # Attach joint unless part is explicitly marked fixed to world.
        j = joint_for_child.get(pid)
        if b["fixed"] and parent_of.get(pid, "world") == "world":
            pass
        elif j is None:
            if not b["fixed"]:
                jname = f"free_{_safe_name(pid)}"
                ET.SubElement(body_el, "freejoint", name=jname)
                created_joint_names[pid] = jname
        else:
            jtype = j["type"]
            jname = f"j_{_safe_name(j['name'])}_{_safe_name(pid)}"
            anchor_local_m = np.asarray(j["anchor"], dtype=float) * 0.001 - com_m
            if jtype == "fixed":
                # Fixed relative to parent body: emit no DOF.
                pass
            elif jtype == "free":
                ET.SubElement(body_el, "freejoint", name=jname)
                created_joint_names[pid] = jname
            elif jtype == "hinge":
                attrs = {
                    "name": jname,
                    "type": "hinge",
                    "pos": _fmt_vec(anchor_local_m),
                    "axis": _fmt_vec(j["axis"]),
                    "damping": f"{max(j['damping'], 0.001):.6g}",
                }
                if j["stiffness"] > 0.0:
                    attrs["stiffness"] = f"{j['stiffness']:.6g}"
                if j["limits"]:
                    attrs["limited"] = "true"
                    attrs["range"] = f"{j['limits'][0]:.4f} {j['limits'][1]:.4f}"
                ET.SubElement(body_el, "joint", **attrs)
                created_joint_names[pid] = jname
                hinge_joints.append(jname)
            elif jtype == "slider":
                attrs = {
                    "name": jname,
                    "type": "slide",
                    "pos": _fmt_vec(anchor_local_m),
                    "axis": _fmt_vec(j["axis"]),
                    "damping": f"{max(j['damping'], 0.001):.6g}",
                }
                if j["stiffness"] > 0.0:
                    attrs["stiffness"] = f"{j['stiffness']:.6g}"
                if j["limits"]:
                    attrs["limited"] = "true"
                    # Convert mm limits to meters for slide joints.
                    attrs["range"] = f"{j['limits'][0] * 0.001:.6f} {j['limits'][1] * 0.001:.6f}"
                ET.SubElement(body_el, "joint", **attrs)
                created_joint_names[pid] = jname
            elif jtype == "ball":
                ET.SubElement(
                    body_el,
                    "joint",
                    name=jname,
                    type="ball",
                    pos=_fmt_vec(anchor_local_m),
                    damping=f"{max(j['damping'], 0.001):.6g}",
                )
                created_joint_names[pid] = jname

        # Visual + collision geom offset so mesh stays aligned with CAD world frame at t=0.
        geom_pos = -com_m
        if props["stl"] is not None:
            ET.SubElement(
                body_el,
                "geom",
                name=f"geom_{_safe_name(pid)}",
                type="mesh",
                mesh=props["mesh_name"],
                pos=_fmt_vec(geom_pos),
                contype="1",
                conaffinity="1",
                friction="0.7 0.005 0.0001",
            )
        else:
            bmin = np.asarray(b["bbox"]["min"], dtype=float) * 0.001
            bmax = np.asarray(b["bbox"]["max"], dtype=float) * 0.001
            half = np.maximum((bmax - bmin) * 0.5, 0.001)
            box_center_local = ((bmin + bmax) * 0.5) - com_m
            ET.SubElement(
                body_el,
                "geom",
                name=f"geom_{_safe_name(pid)}",
                type="box",
                size=_fmt_vec(half),
                pos=_fmt_vec(box_center_local),
                contype="1",
                conaffinity="1",
                friction="0.7 0.005 0.0001",
            )

        for child_id in children_of.get(pid, []):
            _emit_body(body_el, child_id, com_m)

    for root_id in children_of.get("world", []):
        _emit_body(worldbody, root_id, np.zeros(3))

    # Avoid self-collisions between directly parent/child connected bodies (e.g. hinge leaves & pin).
    contact_el = ET.SubElement(mj, "contact")
    for child_id, par_id in parent_of.items():
        if par_id != "world":
            ET.SubElement(
                contact_el,
                "exclude",
                body1=si_props[par_id]["mj_name"],
                body2=si_props[child_id]["mj_name"],
            )

    # Equality constraints (gears and redundant welds).
    if gear_constraints or weld_constraints:
        eq_el = ET.SubElement(mj, "equality")
        for g in gear_constraints:
            j1 = g.get("jointA")
            j2 = g.get("jointB")
            if j1 and j2:
                mj_j1 = next((n for n in created_joint_names.values() if j1 in n), None)
                mj_j2 = next((n for n in created_joint_names.values() if j2 in n), None)
            else:
                cid = _resolve_body_match(g["child"], name_to_id, body_ids)
                pid = _resolve_body_match(g["parent"], name_to_id, body_ids)
                mj_j1 = created_joint_names.get(cid or "")
                mj_j2 = created_joint_names.get(pid or "")
            if mj_j1 and mj_j2 and mj_j1 != mj_j2:
                ratio = float(g.get("ratio", -1.0))
                ET.SubElement(
                    eq_el,
                    "joint",
                    joint1=mj_j1,
                    joint2=mj_j2,
                    polycoef=f"0 {ratio:.6g} 0 0 0",
                )
            else:
                warnings.append(f"Gear equality '{g['name']}' could not resolve both hinge joints.")

        for w in weld_constraints:
            if w["body1"] != "world" and w["body2"] in si_props and w["body1"] in si_props:
                ET.SubElement(
                    eq_el,
                    "weld",
                    body1=si_props[w["body1"]]["mj_name"],
                    body2=si_props[w["body2"]]["mj_name"],
                )

    # Velocity actuator for crank_rpm when a hinge joint is available.
    driven_joint = None
    if abs(float(crank_rpm)) > 1e-6 and hinge_joints:
        driven_joint = hinge_joints[0]
        act_el = ET.SubElement(mj, "actuator")
        ET.SubElement(
            act_el,
            "velocity",
            name="crank_motor",
            joint=driven_joint,
            kv="2.0",
            ctrlrange="-200 200",
        )

    # Write MJCF to temp file and compile with MuJoCo.
    xml_bytes = ET.tostring(mj, encoding="utf-8", xml_declaration=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".xml", delete=False) as tf:
            tf.write(xml_bytes)
            tmp_path = tf.name
        model = mujoco.MjModel.from_xml_path(tmp_path)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    data = mujoco.MjData(model)
    mujoco.mj_forward(model, data)

    # Map MuJoCo body IDs for frame extraction.
    mj_body_ids: dict[str, int] = {}
    for pid, props in si_props.items():
        bid = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_BODY, props["mj_name"])
        if bid >= 0:
            mj_body_ids[pid] = int(bid)

    # Parse optional impulse specification.
    impulse_bid: int | None = None
    impulse_force = np.zeros(3, dtype=float)
    impulse_end_s = 0.05
    if impulse:
        target_ref = str(impulse.get("partId") or impulse.get("body") or impulse.get("target") or "")
        target_pid = _resolve_body_match(target_ref, name_to_id, body_ids) if target_ref else next(
            (pid for pid, b in body_map.items() if not b["fixed"]), None
        )
        if target_pid and target_pid in mj_body_ids:
            impulse_bid = mj_body_ids[target_pid]
            raw_vec = (
                impulse.get("force_N")
                or impulse.get("vector_N")
                or impulse.get("vector")
                or [1.0, 0.0, 0.0]
            )
            impulse_force = np.asarray(raw_vec, dtype=float)
            impulse_end_s = max(dt, float(impulse.get("duration_s", 0.08)))

    if driven_joint and model.nu > 0:
        omega_rad_s = float(crank_rpm) * 2.0 * math.pi / 60.0
        data.ctrl[0] = omega_rad_s

    total_steps = int(round(duration_s / dt))
    sample_every = max(1, int(round((1.0 / fps) / dt)))
    frames: list[dict[str, Any]] = []
    rot_mat = np.zeros(9, dtype=float)

    def _capture_frame(t_val: float) -> None:
        poses: dict[str, dict[str, list[float]]] = {}
        for pid, bid in mj_body_ids.items():
            com_m = si_props[pid]["com_m"]
            xpos = np.asarray(data.xpos[bid], dtype=float)
            xquat = np.asarray(data.xquat[bid], dtype=float)
            if not (np.all(np.isfinite(xpos)) and np.all(np.isfinite(xquat))):
                warnings.append(f"Non-finite state encountered for '{pid}' at t={t_val:.3f}s; stopping.")
                return
            mujoco.mju_quat2Mat(rot_mat, xquat)
            R = rot_mat.reshape(3, 3)
            # Compute translation of the original CAD world-space mesh (in mm).
            origin_m = xpos - R @ com_m
            poses[pid] = {
                "pos": [round(float(origin_m[i] * 1000.0), 4) for i in range(3)],
                "quat": _mj_quat_to_xyzw(xquat),
            }
        frames.append({"t": round(t_val, 4), "poses": poses})

    _capture_frame(0.0)
    for step in range(1, total_steps + 1):
        t_cur = step * dt
        if impulse_bid is not None:
            if t_cur <= impulse_end_s:
                data.xfrc_applied[impulse_bid, :3] = impulse_force
            else:
                data.xfrc_applied[impulse_bid, :3] = 0.0
        mujoco.mj_step(model, data)
        if not np.all(np.isfinite(data.qpos)):
            warnings.append(f"MuJoCo simulation diverged at t={t_cur:.3f}s; truncating replay.")
            break
        if step % sample_every == 0 or step == total_steps:
            _capture_frame(t_cur)

    return {
        "fps": int(fps),
        "durationS": round(duration_s, 3),
        "bodies": bodies,
        "joints": norm_joints,
        "mujocoFrames": frames,
        "warnings": warnings,
    }
