"""3D linear static elasticity FEA solver (gmsh + scikit-fem ElementTetP2, optional cad/CalculiX)."""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any

import numpy as np
from scipy.sparse.linalg import spsolve

_GMSH_LOCK = threading.Lock()

MANDATORY_DISCLAIMER = (
    "Estimate only — unverified linear static simulation. Single-part evaluation omits joints, "
    "tipping, impacts, creep, and full FDM anisotropy/infill. Physically test any load-bearing "
    "or safety-critical part."
)

# Material library: E (MPa), nu (-), yield (MPa), density (g/cm^3), is_fdm (bool).
_MATERIALS: dict[str, dict[str, Any]] = {
    "PLA": {"name": "PLA", "E": 3500.0, "nu": 0.36, "yield": 50.0, "density": 1.24, "is_fdm": True},
    "PETG": {"name": "PETG", "E": 2100.0, "nu": 0.38, "yield": 48.0, "density": 1.27, "is_fdm": True},
    "ABS": {"name": "ABS", "E": 2300.0, "nu": 0.35, "yield": 40.0, "density": 1.04, "is_fdm": True},
    "ASA": {"name": "ASA", "E": 2100.0, "nu": 0.35, "yield": 42.0, "density": 1.07, "is_fdm": True},
    "Nylon-PA12": {"name": "Nylon-PA12", "E": 1700.0, "nu": 0.39, "yield": 55.0, "density": 1.14, "is_fdm": True},
    "TPU": {"name": "TPU", "E": 45.0, "nu": 0.48, "yield": 25.0, "density": 1.21, "is_fdm": True},
    "Aluminum-6061": {"name": "Aluminum-6061", "E": 68900.0, "nu": 0.33, "yield": 276.0, "density": 2.70, "is_fdm": False},
    "Mild-Steel": {"name": "Mild-Steel", "E": 200000.0, "nu": 0.30, "yield": 250.0, "density": 7.85, "is_fdm": False},
    "Stainless-304": {"name": "Stainless-304", "E": 193000.0, "nu": 0.29, "yield": 215.0, "density": 8.00, "is_fdm": False},
    "Birch-Plywood": {"name": "Birch-Plywood", "E": 10500.0, "nu": 0.30, "yield": 40.0, "density": 0.68, "is_fdm": False},
    "Pine-Wood": {"name": "Pine-Wood", "E": 9000.0, "nu": 0.30, "yield": 32.0, "density": 0.50, "is_fdm": False},
}

_MATERIAL_ALIASES: dict[str, str] = {
    "pla": "PLA",
    "petg": "PETG",
    "abs": "ABS",
    "asa": "ASA",
    "nylon": "Nylon-PA12",
    "pa12": "Nylon-PA12",
    "nylonpa12": "Nylon-PA12",
    "tpu": "TPU",
    "aluminum": "Aluminum-6061",
    "aluminium": "Aluminum-6061",
    "al6061": "Aluminum-6061",
    "aluminum6061": "Aluminum-6061",
    "6061": "Aluminum-6061",
    "steel": "Mild-Steel",
    "mildsteel": "Mild-Steel",
    "a36": "Mild-Steel",
    "stainless": "Stainless-304",
    "stainless304": "Stainless-304",
    "ss304": "Stainless-304",
    "304": "Stainless-304",
    "birchplywood": "Birch-Plywood",
    "plywood": "Birch-Plywood",
    "birch": "Birch-Plywood",
    "pinewood": "Pine-Wood",
    "pine": "Pine-Wood",
    "wood": "Pine-Wood",
}


def resolve_material(name: str | None) -> dict[str, Any]:
    """Resolve material name case-insensitively with common engineering aliases."""
    if not name:
        return dict(_MATERIALS["PLA"])
    raw = name.strip()
    if raw in _MATERIALS:
        return dict(_MATERIALS[raw])
    key = raw.lower().replace("-", "").replace("_", "").replace(" ", "")
    canon = _MATERIAL_ALIASES.get(key)
    if canon:
        return dict(_MATERIALS[canon])
    for alias, target in _MATERIAL_ALIASES.items():
        if alias in key or key in alias:
            return dict(_MATERIALS[target])
    return dict(_MATERIALS["PLA"])


def _effective_material_props(
    mat: dict[str, Any],
    infill_percent: float,
    layer_direction: str,
) -> tuple[float, float, float, float, str]:
    """Apply FDM infill% and layer-direction knockdown factors.

    Returns ``(E_eff_MPa, nu, yield_eff_MPa, density_eff_g_cm3, normalized_dir)``.
    For isotropic non-FDM materials at 100% infill in XY orientation, returns exact nominal values.
    """
    infill = max(5.0, min(100.0, float(infill_percent)))
    ldir_raw = (layer_direction or "xy").strip().lower()
    norm_dir = "z" if ldir_raw in ("z", "vertical", "upright", "z-axis", "z_axis") else "xy"

    E = float(mat["E"])
    nu = float(mat["nu"])
    yld = float(mat["yield"])
    rho = float(mat["density"])

    is_fdm = bool(mat.get("is_fdm", False))
    if not is_fdm and infill >= 99.5:
        return E, nu, yld, rho, norm_dir

    f = infill / 100.0
    infill_E = 0.28 + 0.72 * (f ** 0.85)
    infill_Y = 0.30 + 0.70 * (f ** 0.90)
    infill_rho = 0.25 + 0.75 * f

    dir_E = 0.85 if (is_fdm and norm_dir == "z") else 1.0
    dir_Y = 0.58 if (is_fdm and norm_dir == "z") else 1.0

    # Clamp Poisson ratio slightly below 0.5 for numerical stability in linear elasticity.
    nu_safe = min(max(nu, 0.05), 0.485)
    return E * infill_E * dir_E, nu_safe, yld * infill_Y * dir_Y, rho * infill_rho, norm_dir


# ---------------------------------------------------------------------------
# Mesh generation via gmsh (direct in-memory transfer to scikit-fem)
# ---------------------------------------------------------------------------


def _generate_tet_mesh_from_step(step_path: Path) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Mesh a STEP solid with gmsh and return (p [3,N], t [4,E], bbox_min, bbox_max).

    Automatically applies Distance+Threshold refinement around curved surfaces (holes, bores, fillets).
    """
    import gmsh

    with _GMSH_LOCK:
        was_init = bool(gmsh.isInitialized())
        if not was_init:
            gmsh.initialize(interruptible=False)
        try:
            gmsh.model.add("fea_part")
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.option.setNumber("Mesh.Algorithm3D", 1)  # Delaunay
            gmsh.option.setNumber("Mesh.Optimize", 1)
            gmsh.option.setNumber("Mesh.OptimizeNetgen", 0)
            gmsh.option.setNumber("Mesh.ElementOrder", 1)

            gmsh.model.occ.importShapes(str(step_path.resolve()))
            gmsh.model.occ.synchronize()

            vols = gmsh.model.getEntities(dim=3)
            if not vols:
                raise ValueError(f"No 3D solids found in STEP file: {step_path}")

            bbox = gmsh.model.getBoundingBox(-1, -1)
            bmin = np.array(bbox[:3], dtype=float)
            bmax = np.array(bbox[3:], dtype=float)
            dims = np.maximum(bmax - bmin, 1e-3)
            min_dim = float(np.min(dims))
            max_dim = float(np.max(dims))

            # Compute volume-aware mesh size so thick chunky blocks stay under ~3,500 TET elements
            # while thin plates and slender beams keep 2+ P2 elements through thickness.
            vol_est = 0.0
            try:
                for dim, tag in vols:
                    vol_est += abs(float(gmsh.model.occ.getMass(dim, tag)))
            except Exception:
                vol_est = float(dims[0] * dims[1] * dims[2])
            if vol_est <= 1e-3:
                vol_est = float(dims[0] * dims[1] * dims[2])

            h_vol = ((vol_est / 2600.0) * 8.485) ** (1.0 / 3.0)
            h_max = max(min(max_dim / 18.0, max(min_dim * 0.65, max_dim / 60.0)), h_vol)
            h_max = max(h_max, max_dim / 45.0)
            h_min = max(h_max * 0.25, min_dim * 0.08, 0.2)

            # Detect curved surfaces (cylinders/holes/fillets) for local mesh refinement.
            curved_surfs: list[int] = []
            min_curved_span = float("inf")
            for dim, tag in gmsh.model.getEntities(dim=2):
                stype = ""
                try:
                    stype = str(gmsh.model.getType(dim, tag))
                except Exception:
                    continue
                if stype in ("Cylinder", "Cone", "Torus", "Sphere", "BSpline", "Bezier"):
                    curved_surfs.append(int(tag))
                    sb = gmsh.model.getBoundingBox(dim, tag)
                    sdims = [abs(sb[3] - sb[0]), abs(sb[4] - sb[1]), abs(sb[5] - sb[2])]
                    # Pick the two smaller spans as rough hole/fillet diameter estimate.
                    sdims.sort()
                    span = sdims[1] if len(sdims) >= 2 else sdims[0]
                    if span > 0.1:
                        min_curved_span = min(min_curved_span, span)

            def _apply_sizing(cur_h_max: float, cur_h_min: float, cur_field_id: int | None) -> int | None:
                gmsh.option.setNumber("Mesh.CharacteristicLengthMax", cur_h_max)
                gmsh.option.setNumber("Mesh.CharacteristicLengthMin", cur_h_min)
                gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 14)
                gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 1)
                if cur_field_id is not None:
                    try:
                        gmsh.model.mesh.field.remove(cur_field_id)
                    except Exception:
                        pass
                if curved_surfs:
                    r_est = 0.5 * min_curved_span if math.isfinite(min_curved_span) else cur_h_max
                    h_fine = max(min(cur_h_max * 0.48, r_est * 0.34), cur_h_max * 0.30, 0.35)
                    dist_max = max(r_est * 1.9, cur_h_max * 2.4)
                    f_dist = gmsh.model.mesh.field.add("Distance")
                    gmsh.model.mesh.field.setNumbers(f_dist, "SurfacesList", curved_surfs)
                    gmsh.model.mesh.field.setNumber(f_dist, "Sampling", 24)

                    f_thr = gmsh.model.mesh.field.add("Threshold")
                    gmsh.model.mesh.field.setNumber(f_thr, "InField", f_dist)
                    gmsh.model.mesh.field.setNumber(f_thr, "SizeMin", h_fine)
                    gmsh.model.mesh.field.setNumber(f_thr, "SizeMax", cur_h_max)
                    gmsh.model.mesh.field.setNumber(f_thr, "DistMin", max(r_est * 0.2, 0.3))
                    gmsh.model.mesh.field.setNumber(f_thr, "DistMax", dist_max)
                    gmsh.model.mesh.field.setAsBackgroundMesh(f_thr)
                    gmsh.option.setNumber("Mesh.CharacteristicLengthMin", min(cur_h_min, h_fine))
                    return int(f_thr)
                return None

            def _extract_tet4() -> tuple[np.ndarray, np.ndarray]:
                node_tags, coords, _ = gmsh.model.mesh.getNodes()
                etypes, _, enodes = gmsh.model.mesh.getElements(dim=3)
                if len(etypes) == 0:
                    raise RuntimeError("gmsh generated zero 3D elements.")
                tet_nodes = None
                for et, en in zip(etypes, enodes):
                    if int(et) == 4:
                        tet_nodes = np.asarray(en, dtype=np.int64).reshape(-1, 4)
                        break
                if tet_nodes is None or len(tet_nodes) == 0:
                    raise RuntimeError(f"gmsh did not produce TET4 elements (found types: {list(etypes)}).")
                tags_arr = np.asarray(node_tags, dtype=np.int64)
                order = np.argsort(tags_arr)
                sorted_tags = tags_arr[order]
                mapped = order[np.searchsorted(sorted_tags, tet_nodes)]
                p_all = np.asarray(coords, dtype=float).reshape(-1, 3)
                used = np.unique(mapped)
                remap = np.full(len(p_all), -1, dtype=np.int64)
                remap[used] = np.arange(len(used), dtype=np.int64)
                return p_all[used].T.copy(), remap[mapped].T.copy()

            # Safeguard against excessive P2 DOF counts (SuperLU scales steeply past ~25k DOFs).
            cur_h_max, cur_h_min = h_max, h_min
            field_id: int | None = None
            max_tets = 4200
            p, t = np.zeros((3, 0)), np.zeros((4, 0), dtype=np.int64)
            for _attempt in range(3):
                field_id = _apply_sizing(cur_h_max, cur_h_min, field_id)
                gmsh.model.mesh.generate(3)
                p, t = _extract_tet4()
                if t.shape[1] <= max_tets:
                    break
                scale = (t.shape[1] / (max_tets * 0.72)) ** (1.0 / 3.0)
                cur_h_max *= max(scale, 1.25)
                cur_h_min *= max(scale, 1.25)
                gmsh.model.mesh.clear()

            return p, t, bmin, bmax
        finally:
            try:
                gmsh.model.remove()
            except Exception:
                pass
            if not was_init:
                try:
                    gmsh.finalize()
                except Exception:
                    pass


# ---------------------------------------------------------------------------
# Face / facet selection helpers
# ---------------------------------------------------------------------------


def _boundary_facet_geometry(mesh: Any) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Return (bfacets, centroids [F,3], outward_normals [F,3], areas [F])."""
    bf = mesh.boundary_facets()
    f_nodes = mesh.facets[:, bf]  # (3, F)
    v0 = mesh.p[:, f_nodes[0]].T
    v1 = mesh.p[:, f_nodes[1]].T
    v2 = mesh.p[:, f_nodes[2]].T
    centroids = (v0 + v1 + v2) / 3.0
    cross = np.cross(v1 - v0, v2 - v0)
    dbl_area = np.linalg.norm(cross, axis=1)
    areas = 0.5 * dbl_area
    normals = np.divide(cross, np.maximum(dbl_area[:, None], 1e-12))

    # Orient normals outward relative to the adjacent tet centroid.
    adj_tets = mesh.f2t[0, bf]
    tet_centroids = mesh.p[:, mesh.t[:, adj_tets]].mean(axis=1).T
    dot_out = np.einsum("ij,ij->i", normals, centroids - tet_centroids)
    flip = dot_out < 0.0
    normals[flip] *= -1.0
    return bf, centroids, normals, areas


def _select_facets(
    spec: dict[str, Any],
    bfacets: np.ndarray,
    centroids: np.ndarray,
    normals: np.ndarray,
    bmin: np.ndarray,
    bmax: np.ndarray,
) -> np.ndarray:
    """Select boundary facet indices matching a selector, bbox, or point+radius spec."""
    dims = np.maximum(bmax - bmin, 1e-3)
    tol = np.maximum(dims * 1e-2, 0.08)

    sel = spec.get("selector")
    if isinstance(sel, str):
        key = sel.strip().lower().replace("-", "_")
        if key in ("min_x", "x_min", "left"):
            mask = (centroids[:, 0] <= bmin[0] + tol[0]) & (normals[:, 0] < -0.5)
        elif key in ("max_x", "x_max", "right"):
            mask = (centroids[:, 0] >= bmax[0] - tol[0]) & (normals[:, 0] > 0.5)
        elif key in ("min_y", "y_min", "front"):
            mask = (centroids[:, 1] <= bmin[1] + tol[1]) & (normals[:, 1] < -0.5)
        elif key in ("max_y", "y_max", "back"):
            mask = (centroids[:, 1] >= bmax[1] - tol[1]) & (normals[:, 1] > 0.5)
        elif key in ("min_z", "z_min", "bottom"):
            mask = (centroids[:, 2] <= bmin[2] + tol[2]) & (normals[:, 2] < -0.5)
        elif key in ("max_z", "z_max", "top"):
            mask = (centroids[:, 2] >= bmax[2] - tol[2]) & (normals[:, 2] > 0.5)
        else:
            mask = np.zeros(len(bfacets), dtype=bool)
        # Fallback relaxing normal test if curved/chamfered end face had few matches.
        if not np.any(mask):
            if "min_x" in key or key in ("x_min", "left"):
                mask = centroids[:, 0] <= bmin[0] + tol[0] * 1.5
            elif "max_x" in key or key in ("x_max", "right"):
                mask = centroids[:, 0] >= bmax[0] - tol[0] * 1.5
            elif "min_y" in key or key in ("y_min", "front"):
                mask = centroids[:, 1] <= bmin[1] + tol[1] * 1.5
            elif "max_y" in key or key in ("y_max", "back"):
                mask = centroids[:, 1] >= bmax[1] - tol[1] * 1.5
            elif "min_z" in key or key in ("z_min", "bottom"):
                mask = centroids[:, 2] <= bmin[2] + tol[2] * 1.5
            elif "max_z" in key or key in ("z_max", "top"):
                mask = centroids[:, 2] >= bmax[2] - tol[2] * 1.5
        return bfacets[mask]

    bbox = spec.get("bbox")
    if isinstance(bbox, (list, tuple)) and len(bbox) == 6:
        x0, y0, z0, x1, y1, z1 = [float(v) for v in bbox]
        mask = (
            (centroids[:, 0] >= x0 - 0.05) & (centroids[:, 0] <= x1 + 0.05)
            & (centroids[:, 1] >= y0 - 0.05) & (centroids[:, 1] <= y1 + 0.05)
            & (centroids[:, 2] >= z0 - 0.05) & (centroids[:, 2] <= z1 + 0.05)
        )
        return bfacets[mask]

    pt = spec.get("point")
    if isinstance(pt, (list, tuple)) and len(pt) == 3:
        center = np.asarray(pt, dtype=float)
        radius = max(float(spec.get("radius", np.max(dims) * 0.08)), 0.5)
        dists = np.linalg.norm(centroids - center[None, :], axis=1)
        mask = dists <= radius
        if not np.any(mask) and len(dists):
            mask[int(np.argmin(dists))] = True
        return bfacets[mask]

    return np.array([], dtype=np.int64)


# ---------------------------------------------------------------------------
# Analytical hand-calc cross-check
# ---------------------------------------------------------------------------


def _compute_hand_calc(
    bmin: np.ndarray,
    bmax: np.ndarray,
    E_eff: float,
    fixed_faces: list[dict[str, Any]],
    loads: list[dict[str, Any]],
    fea_peak_stress: float,
    fea_max_disp: float,
    has_hole: bool,
) -> dict[str, Any]:
    """Estimate textbook beam bending or axial tension stress/deflection for cross-checking."""
    dims = np.maximum(bmax - bmin, 1e-3)
    axes = ("x", "y", "z")
    axis_idx = {"x": 0, "y": 1, "z": 2}

    # Determine dominant span axis from fixed face selector or longest dimension.
    span_ax = int(np.argmax(dims))
    fixed_sel = str(fixed_faces[0].get("selector") or "").lower() if fixed_faces else ""
    for a, idx in axis_idx.items():
        if fixed_sel.endswith(f"_{a}") or fixed_sel in (f"{a}_min", f"{a}_max"):
            span_ax = idx
            break
    L = float(dims[span_ax])

    # Aggregate explicit force loads.
    total_F = np.zeros(3, dtype=float)
    for ld in loads:
        if str(ld.get("type") or "force").lower() == "force":
            vec = ld.get("vector_N") or ld.get("force_N") or [0.0, 0.0, 0.0]
            total_F += np.asarray(vec, dtype=float)
    F_mag = float(np.linalg.norm(total_F))
    if F_mag < 1e-9:
        return {
            "formula": "Gravity / pressure load — no single point-force beam formula",
            "stressMPa": round(fea_peak_stress, 3),
            "deflectionMm": round(fea_max_disp, 4),
            "deltaPct": 0.0,
        }

    f_abs = np.abs(total_F)
    f_ax = int(np.argmax(f_abs))
    other_axes = [i for i in range(3) if i != span_ax]

    if f_ax == span_ax:
        # Axial tension / compression.
        A_gross = float(dims[other_axes[0]] * dims[other_axes[1]])
        if has_hole:
            # Approximate net-section stress with typical circular-hole factor.
            stress = (F_mag / max(A_gross * 0.75, 1e-3)) * 2.42
            formula = f"Axial w/ hole: K_t · F/A_net (F={F_mag:.1f} N, A_gross={A_gross:.1f} mm²)"
        else:
            stress = F_mag / max(A_gross, 1e-3)
            formula = f"Axial: σ = F/A (F={F_mag:.1f} N, A={A_gross:.1f} mm²)"
        defl = (F_mag * L) / max(E_eff * A_gross, 1e-3)
    else:
        # Cantilever bending: h is along load axis, b is the remaining transverse axis!
        h = float(dims[f_ax])
        b_idx = next(i for i in range(3) if i not in (span_ax, f_ax))
        b = float(dims[b_idx])
        I = b * (h ** 3) / 12.0
        c = 0.5 * h
        stress = (F_mag * L * c) / max(I, 1e-6)
        defl = (F_mag * (L ** 3)) / max(3.0 * E_eff * I, 1e-6)
        formula = (
            f"Cantilever: σ=F·L·c/I, δ=F·L³/(3·E·I) "
            f"(L={L:.1f}, b={b:.1f}, h={h:.1f} mm, I={I:.1f} mm⁴, {axes[span_ax].upper()}-span/{axes[f_ax].upper()}-load)"
        )

    delta_pct = abs(fea_peak_stress - stress) / max(abs(stress), 1e-6) * 100.0
    return {
        "formula": formula,
        "stressMPa": round(stress, 3),
        "deflectionMm": round(defl, 4),
        "deltaPct": round(delta_pct, 2),
    }


# ---------------------------------------------------------------------------
# scikit-fem P2 quadratic tetrahedral solver
# ---------------------------------------------------------------------------


def _solve_with_skfem(
    step_path: Path,
    E_eff: float,
    nu: float,
    rho_eff: float,
    fixed_faces: list[dict[str, Any]],
    loads: list[dict[str, Any]],
) -> dict[str, Any]:
    """Run 3D linear static elasticity using gmsh TET mesh + scikit-fem ElementTetP2."""
    from skfem import (
        Basis,
        BilinearForm,
        ElementTetP2,
        ElementVector,
        FacetBasis,
        LinearForm,
        MeshTet,
        condense,
    )
    from skfem.helpers import ddot, dot, eye, sym_grad, trace

    p, t, bmin, bmax = _generate_tet_mesh_from_step(step_path)
    mesh = MeshTet(p, t)
    elem = ElementVector(ElementTetP2())
    basis = Basis(mesh, elem)

    lam = E_eff * nu / ((1.0 + nu) * (1.0 - 2.0 * nu))
    mu = E_eff / (2.0 * (1.0 + nu))

    def C_tensor(eps: Any) -> Any:
        return 2.0 * mu * eps + lam * eye(trace(eps), 3)

    @BilinearForm
    def a_form(u: Any, v: Any, w: Any) -> Any:
        return ddot(C_tensor(sym_grad(u)), sym_grad(v))

    K = a_form.assemble(basis)
    F_vec = np.zeros(basis.N, dtype=float)

    bfacets, centroids, normals, areas = _boundary_facet_geometry(mesh)
    facet_area_map = {int(f): float(a) for f, a in zip(bfacets, areas)}

    # Assemble loads.
    for ld in loads:
        ltype = str(ld.get("type") or "force").strip().lower()
        if ltype == "gravity":
            vg = np.asarray(ld.get("vector_g") or [0.0, 0.0, -1.0], dtype=float)
            # 1 g/cm^3 = 1e-6 kg/mm^3; g = 9.81 m/s^2 -> body force = 9.81e-6 N/mm^3 per g/cm^3.
            b_force = rho_eff * 9.81e-6 * vg

            @LinearForm
            def g_form(v: Any, w: Any) -> Any:
                return b_force[0] * v[0] + b_force[1] * v[1] + b_force[2] * v[2]

            F_vec += g_form.assemble(basis)
            continue

        sel_facets = _select_facets(ld, bfacets, centroids, normals, bmin, bmax)
        if len(sel_facets) == 0:
            continue

        if ltype == "force":
            vec_N = np.asarray(ld.get("vector_N") or ld.get("force_N") or [0.0, 0.0, 0.0], dtype=float)
            total_area = sum(facet_area_map[int(f)] for f in sel_facets)
            if total_area <= 1e-9:
                continue
            traction = vec_N / total_area
            fbasis = FacetBasis(mesh, elem, facets=sel_facets)

            @LinearForm
            def t_form(v: Any, w: Any) -> Any:
                return traction[0] * v[0] + traction[1] * v[1] + traction[2] * v[2]

            F_vec += t_form.assemble(fbasis)

        elif ltype == "pressure":
            p_mpa = float(ld.get("pressure_MPa", 0.0))
            fbasis = FacetBasis(mesh, elem, facets=sel_facets)

            @LinearForm
            def p_form(v: Any, w: Any) -> Any:
                # Positive pressure pushes inward opposite outward facet normal w.n.
                return -p_mpa * dot(w.n, v)

            F_vec += p_form.assemble(fbasis)

    # Collect fixed Dirichlet DOFs.
    fixed_facets_list: list[np.ndarray] = []
    for ff in fixed_faces:
        sf = _select_facets(ff, bfacets, centroids, normals, bmin, bmax)
        if len(sf) > 0:
            fixed_facets_list.append(sf)
    if not fixed_facets_list:
        raise ValueError("No boundary facets matched fixed_faces specification.")
    fixed_facets = np.unique(np.concatenate(fixed_facets_list))
    D = basis.get_dofs(facets=fixed_facets).all()

    # Solve linear system K u = F with Dirichlet boundary conditions.
    # For large 3D SPD systems (>14k free DOFs), Jacobi-preconditioned CG avoids O(N^2) SuperLU blowup.
    Kc, Fc, uc, I_idx = condense(K, F_vec, D=D)
    u = np.zeros(basis.N, dtype=float)
    if Kc.shape[0] > 14000:
        from scipy.sparse.linalg import LinearOperator, cg

        diag = Kc.diagonal()
        inv_diag = np.where(np.abs(diag) > 1e-18, 1.0 / diag, 1.0)
        M_jac = LinearOperator(Kc.shape, matvec=lambda x: inv_diag * x, dtype=float)
        x_cg, info = cg(Kc, Fc, rtol=1e-6, atol=1e-12, maxiter=2500, M=M_jac)
        if info == 0 and np.all(np.isfinite(x_cg)):
            u[I_idx] = x_cg
        else:
            u[I_idx] = spsolve(Kc, Fc)
    else:
        u[I_idx] = spsolve(Kc, Fc)

    # Extract vertex displacements (first mesh.nvertices nodes map directly via vertex_dofs or doflocs).
    u_grad = basis.interpolate(u).grad  # shape (3, 3, E, n_qp)
    eps = 0.5 * (u_grad + np.swapaxes(u_grad, 0, 1))
    tr_eps = eps[0, 0] + eps[1, 1] + eps[2, 2]
    sig = 2.0 * mu * eps
    sig[0, 0] += lam * tr_eps
    sig[1, 1] += lam * tr_eps
    sig[2, 2] += lam * tr_eps

    sxx, syy, szz = sig[0, 0], sig[1, 1], sig[2, 2]
    sxy, sxz, syz = sig[0, 1], sig[0, 2], sig[1, 2]
    vm_qp = np.sqrt(
        np.maximum(
            0.5 * ((sxx - syy) ** 2 + (syy - szz) ** 2 + (szz - sxx) ** 2)
            + 3.0 * (sxy ** 2 + sxz ** 2 + syz ** 2),
            0.0,
        )
    )  # shape (E, n_qp)

    # Recover smooth nodal Von Mises stresses at mesh vertices via volume-weighted element recovery.
    vm_elem = vm_qp.mean(axis=1)  # (E,)
    elem_vol = np.abs(mesh.dx) if hasattr(mesh, "dx") else np.ones(mesh.nelements)
    if elem_vol.ndim > 1:
        elem_vol = elem_vol.sum(axis=1)

    # Project the 6 smooth symmetric Cauchy stress components onto P1 vertex basis
    # before computing Von Mises. Projecting scalar VM directly introduces Gibbs ringing
    # across the |z - neutral_axis| cusp; projecting smooth tensor components eliminates it.
    from scipy.sparse.linalg import splu
    from skfem import ElementTetP1

    n_verts = mesh.nvertices
    p1_proj = Basis(mesh, ElementTetP1(), intorder=2 * basis.elem.maxdeg)

    @BilinearForm
    def mass_p1(uh: Any, vh: Any, w: Any) -> Any:
        return uh * vh

    @LinearForm
    def rhs_comp(vh: Any, w: Any) -> Any:
        return w.field * vh

    M_lu = splu(mass_p1.assemble(p1_proj).tocsc())
    sxx_n = M_lu.solve(rhs_comp.assemble(p1_proj, field=sxx))
    syy_n = M_lu.solve(rhs_comp.assemble(p1_proj, field=syy))
    szz_n = M_lu.solve(rhs_comp.assemble(p1_proj, field=szz))
    sxy_n = M_lu.solve(rhs_comp.assemble(p1_proj, field=sxy))
    sxz_n = M_lu.solve(rhs_comp.assemble(p1_proj, field=sxz))
    syz_n = M_lu.solve(rhs_comp.assemble(p1_proj, field=syz))
    vm_nodes = np.sqrt(
        np.maximum(
            0.5 * ((sxx_n - syy_n) ** 2 + (syy_n - szz_n) ** 2 + (szz_n - sxx_n) ** 2)
            + 3.0 * (sxy_n ** 2 + sxz_n ** 2 + syz_n ** 2),
            0.0,
        )
    )

    # Map vertex displacements directly from the P2 vector basis.
    # In scikit-fem, ElementVector(ElementTetP2()) orders vertex DOFs as [0..V-1] per component via nodal_dofs.
    nd = basis.nodal_dofs  # shape (3, nvertices)
    disp_verts = np.column_stack([u[nd[0]], u[nd[1]], u[nd[2]]])  # (V, 3)

    # Extract exterior surface triangles with guaranteed outward normals.
    bf = bfacets
    f_nodes = mesh.facets[:, bf]  # (3, F)
    adj_tets = mesh.f2t[0, bf]
    tet_c = mesh.p[:, mesh.t[:, adj_tets]].mean(axis=1).T
    v0 = mesh.p[:, f_nodes[0]].T
    v1 = mesh.p[:, f_nodes[1]].T
    v2 = mesh.p[:, f_nodes[2]].T
    tri_c = (v0 + v1 + v2) / 3.0
    tri_n = np.cross(v1 - v0, v2 - v0)
    flip = np.einsum("ij,ij->i", tri_n, tri_c - tet_c) < 0.0
    tris = f_nodes.T.copy()
    tris[flip] = tris[flip][:, [0, 2, 1]]

    # Compact to surface vertices only for lightweight Three.js transfer.
    surf_verts_used = np.unique(tris)
    v_remap = np.full(n_verts, -1, dtype=np.int64)
    v_remap[surf_verts_used] = np.arange(len(surf_verts_used), dtype=np.int64)
    surf_pos = mesh.p[:, surf_verts_used].T  # (Ns, 3)
    surf_tris = v_remap[tris]  # (F, 3)
    surf_vm = vm_nodes[surf_verts_used]
    surf_disp = disp_verts[surf_verts_used]

    # Compute smooth outward vertex normals on the surface mesh.
    p0 = surf_pos[surf_tris[:, 0]]
    p1 = surf_pos[surf_tris[:, 1]]
    p2 = surf_pos[surf_tris[:, 2]]
    fn = np.cross(p1 - p0, p2 - p0)
    v_norm = np.zeros_like(surf_pos)
    np.add.at(v_norm, surf_tris[:, 0], fn)
    np.add.at(v_norm, surf_tris[:, 1], fn)
    np.add.at(v_norm, surf_tris[:, 2], fn)
    n_len = np.linalg.norm(v_norm, axis=1)
    surf_normals = np.divide(v_norm, np.maximum(n_len[:, None], 1e-12))

    # Peak stress & max deflection.
    disp_mags = np.linalg.norm(disp_verts, axis=1)
    max_disp = float(np.max(disp_mags))
    # Prefer the surface peak (where max bending/hole-rim stress occurs) while cross-checking volumetric peak.
    surf_peak_idx = int(np.argmax(surf_vm))
    peak_vm = float(surf_vm[surf_peak_idx])
    peak_loc = [round(float(v), 3) for v in surf_pos[surf_peak_idx]]

    # Quick check whether the part has a curved interior hole (used only for hand-calc label).
    has_hole = len(surf_verts_used) > 0 and float(np.sum(np.abs(elem_vol))) < float(np.prod(bmax - bmin)) * 0.99

    return {
        "backend": "scikit-fem",
        "bmin": bmin,
        "bmax": bmax,
        "has_hole": has_hole,
        "peakVonMisesMPa": peak_vm,
        "maxDeflectionMm": max_disp,
        "peakLocation": peak_loc,
        "mesh": {
            "positions": [round(float(x), 4) for x in surf_pos.reshape(-1)],
            "normals": [round(float(x), 4) for x in surf_normals.reshape(-1)],
            "indices": [int(i) for i in surf_tris.reshape(-1)],
            "vonMisesMPa": [round(float(x), 4) for x in surf_vm],
            "displacements": [round(float(x), 6) for x in surf_disp.reshape(-1)],
        },
        "qpMaxVm": float(np.max(vm_qp)),
        "elemMaxVm": float(np.max(vm_elem)),
    }


# ---------------------------------------------------------------------------
# Optional cad step solve backend (when explicitly requested or cached)
# ---------------------------------------------------------------------------


def _select_cad_face_refs(
    faces: list[dict[str, Any]],
    spec: dict[str, Any],
    bmin: np.ndarray,
    bmax: np.ndarray,
) -> list[str]:
    """Map our selector/bbox/point BC spec to `cad step solve` face reference strings."""
    if spec.get("faces") and isinstance(spec["faces"], list):
        return [str(f) for f in spec["faces"] if f]
    if not faces:
        return []

    dims = np.maximum(bmax - bmin, 1e-3)
    tol = max(float(np.min(dims)) * 0.08, 0.5)
    sel = str(spec.get("selector") or "").strip().lower()
    matched: list[str] = []

    if sel in ("min_x", "max_x", "min_y", "max_y", "min_z", "max_z"):
        axis_idx = {"x": 0, "y": 1, "z": 2}[sel[-1]]
        is_min = sel.startswith("min")
        target = float(bmin[axis_idx] if is_min else bmax[axis_idx])
        desired_n = -1.0 if is_min else 1.0
        for f in faces:
            c = f.get("center_mm") or [0.0, 0.0, 0.0]
            n = f.get("normal")
            on_plane = abs(float(c[axis_idx]) - target) <= tol
            aligned = (n is None) or (float(n[axis_idx]) * desired_n > 0.5)
            if on_plane and aligned:
                matched.append(str(f["ref"]))
        if not matched:
            best = (min if is_min else max)(faces, key=lambda f: float((f.get("center_mm") or [0, 0, 0])[axis_idx]))
            matched.append(str(best["ref"]))
        return matched

    if "bbox" in spec and isinstance(spec["bbox"], (list, tuple)) and len(spec["bbox"]) == 6:
        x0, y0, z0, x1, y1, z1 = [float(v) for v in spec["bbox"]]
        for f in faces:
            c = f.get("center_mm") or [0.0, 0.0, 0.0]
            if (
                x0 - tol <= float(c[0]) <= x1 + tol
                and y0 - tol <= float(c[1]) <= y1 + tol
                and z0 - tol <= float(c[2]) <= z1 + tol
            ):
                matched.append(str(f["ref"]))
        if matched:
            return matched

    if "point" in spec and isinstance(spec["point"], (list, tuple)) and len(spec["point"]) == 3:
        pt = np.asarray(spec["point"], dtype=float)
        rad = max(float(spec.get("radius", max(tol, 3.0))), 0.5)
        for f in faces:
            c = np.asarray(f.get("center_mm") or [0.0, 0.0, 0.0], dtype=float)
            if float(np.linalg.norm(c - pt)) <= rad + tol:
                matched.append(str(f["ref"]))
        if matched:
            return matched
        best = min(
            faces,
            key=lambda f: float(np.linalg.norm(np.asarray(f.get("center_mm") or [0.0, 0.0, 0.0], dtype=float) - pt)),
        )
        return [str(best["ref"])]

    return [str(faces[0]["ref"])]


def _build_cad_study_dict(
    mat_name: str,
    E_eff: float,
    nu: float,
    yield_eff: float,
    rho_eff_g_cm3: float,
    faces: list[dict[str, Any]],
    fixed_faces: list[dict[str, Any]],
    loads: list[dict[str, Any]],
    bmin: np.ndarray,
    bmax: np.ndarray,
) -> dict[str, Any]:
    """Build a schema-valid study dict accepted by `cad._internal.fea.study.parse_study`."""
    cad_fixtures: list[dict[str, Any]] = []
    for fx in fixed_faces:
        refs = _select_cad_face_refs(faces, fx, bmin, bmax)
        if refs:
            ftype = str(fx.get("type") or "fixed").strip().lower()
            if ftype not in ("fixed", "roller"):
                ftype = "fixed"
            cad_fixtures.append({"faces": refs, "type": ftype})
    if not cad_fixtures and faces:
        refs = _select_cad_face_refs(faces, {"selector": "min_x"}, bmin, bmax)
        cad_fixtures.append({"faces": refs, "type": "fixed"})

    cad_loads: list[dict[str, Any]] = []
    for ld in loads:
        ltype = str(ld.get("type") or "force").strip().lower()
        if ltype in ("gravity", "acceleration"):
            vec_g = [float(v) for v in (ld.get("vector_g") or [0.0, 0.0, -1.0])]
            cad_loads.append({"type": ltype, "vector_g": vec_g})
        elif ltype == "pressure":
            refs = _select_cad_face_refs(faces, ld, bmin, bmax)
            if refs:
                cad_loads.append(
                    {
                        "faces": refs,
                        "type": "pressure",
                        "pressure_MPa": float(ld.get("pressure_MPa", 0.1)),
                    }
                )
        else:
            refs = _select_cad_face_refs(faces, ld, bmin, bmax)
            if refs:
                vec = [float(v) for v in (ld.get("vector_N") or [0.0, 0.0, -50.0])]
                cad_loads.append({"faces": refs, "type": "force", "vector_N": vec})

    return {
        "material": {
            "name": str(mat_name),
            "E_MPa": float(E_eff),
            "nu": float(nu),
            "yield_MPa": float(yield_eff),
            "density_t_per_mm3": float(rho_eff_g_cm3) * 1e-9,
        },
        "fixtures": cad_fixtures,
        "loads": cad_loads,
    }


def _run_cad_step_solve(
    step_path: Path,
    mat: dict[str, Any],
    E_eff: float,
    nu: float,
    yield_eff: float,
    rho_eff: float,
    fixed_faces: list[dict[str, Any]],
    loads: list[dict[str, Any]],
) -> dict[str, Any]:
    """Invoke `cad step solve` (DO_NOT_TRACK=1) and parse result.json + result.vtu via meshio."""
    import meshio

    cad_bin = shutil.which("cad")
    if not cad_bin:
        candidate = Path(os.sys.executable).parent / "cad"
        if candidate.exists():
            cad_bin = str(candidate)
    if not cad_bin:
        raise RuntimeError("cad CLI not found on PATH.")

    env = dict(os.environ)
    env["DO_NOT_TRACK"] = "1"

    # Step 1: Run setup mode (no --study) to discover exact face refs, centers, and normals.
    setup_proc = subprocess.run(
        [cad_bin, "step", "solve", str(step_path), "--json"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if setup_proc.returncode != 0:
        raise RuntimeError(f"cad step solve setup failed ({setup_proc.returncode}): {setup_proc.stderr or setup_proc.stdout}")
    setup_lines = [ln for ln in setup_proc.stdout.splitlines() if ln.strip()]
    setup_data = json.loads(setup_lines[-1]) if setup_lines else {}
    faces = list(setup_data.get("faces") or [])
    if not faces:
        raise RuntimeError("cad step solve setup returned no selectable faces.")

    centers = np.asarray([f.get("center_mm") or [0.0, 0.0, 0.0] for f in faces], dtype=float)
    bmin_est = np.min(centers, axis=0)
    bmax_est = np.max(centers, axis=0)

    study = _build_cad_study_dict(
        mat_name=mat["name"],
        E_eff=E_eff,
        nu=nu,
        yield_eff=yield_eff,
        rho_eff_g_cm3=rho_eff,
        faces=faces,
        fixed_faces=fixed_faces,
        loads=loads,
        bmin=bmin_est,
        bmax=bmax_est,
    )

    with tempfile.TemporaryDirectory() as td:
        out_dir = Path(td) / "out"
        study_file = Path(td) / "study.json"
        study_file.write_text(json.dumps(study), encoding="utf-8")
        proc = subprocess.run(
            [cad_bin, "step", "solve", str(step_path), "--study", str(study_file), "--out", str(out_dir), "--json"],
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"cad step solve failed ({proc.returncode}): {proc.stderr or proc.stdout}")

        res_json = out_dir / "result.json"
        res_vtu = out_dir / "result.vtu"
        if res_json.exists():
            summary = json.loads(res_json.read_text(encoding="utf-8"))
        else:
            out_lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
            summary = json.loads(out_lines[-1]) if out_lines else {}
        meas = summary.get("measurements") if isinstance(summary.get("measurements"), dict) else summary

        pos: list[float] = []
        normals: list[float] = []
        indices: list[int] = []
        vm_list: list[float] = []
        disp_list: list[float] = []
        peak_vm = float(
            meas.get("max_von_mises_MPa")
            or meas.get("max_von_mises_mpa")
            or meas.get("peakVonMisesMPa")
            or 0.0
        )
        max_disp = float(
            meas.get("max_displacement_mm")
            or meas.get("maxDeflectionMm")
            or 0.0
        )
        peak_loc = meas.get("max_von_mises_at_mm") or meas.get("peak_location") or [0.0, 0.0, 0.0]

        if res_vtu.exists():
            m = meshio.read(str(res_vtu))
            pts = np.asarray(m.points, dtype=float)
            pos = [round(float(x), 4) for x in pts.reshape(-1)]
            normals = [0.0] * len(pos)
            for block in m.cells:
                if block.type in ("triangle",):
                    indices = [int(i) for i in block.data.reshape(-1)]
                    break
            for k, arr in m.point_data.items():
                kl = k.lower()
                if "mises" in kl or "stress" in kl:
                    vm_arr = np.asarray(arr, dtype=float).reshape(-1)
                    vm_list = [round(float(x), 4) for x in vm_arr]
                    if vm_arr.size:
                        idx = int(np.argmax(vm_arr))
                        peak_vm = max(peak_vm, float(vm_arr[idx]))
                        peak_loc = [round(float(v), 3) for v in pts[idx]]
                elif "disp" in kl:
                    d_arr = np.asarray(arr, dtype=float).reshape(-1, 3)
                    disp_list = [round(float(x), 6) for x in d_arr.reshape(-1)]
                    if d_arr.size:
                        max_disp = max(max_disp, float(np.max(np.linalg.norm(d_arr, axis=1))))

        bmin = np.min(np.asarray(pos).reshape(-1, 3), axis=0) if pos else bmin_est
        bmax = np.max(np.asarray(pos).reshape(-1, 3), axis=0) if pos else bmax_est
        return {
            "backend": "cad",
            "bmin": bmin,
            "bmax": bmax,
            "has_hole": False,
            "peakVonMisesMPa": peak_vm,
            "maxDeflectionMm": max_disp,
            "peakLocation": peak_loc,
            "mesh": {
                "positions": pos,
                "normals": normals,
                "indices": indices,
                "vonMisesMPa": vm_list,
                "displacements": disp_list,
            },
        }


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def run_stress_test(
    step_path: Path,
    part_id: str,
    material: str,
    infill_percent: float = 100.0,
    layer_direction: str = "xy",
    fixed_faces: list[dict] | None = None,
    loads: list[dict] | None = None,
    backend: str = "auto",
) -> dict:
    """Run a 3D linear static FEA stress test on a STEP solid and return an FEAResult dict."""
    step_path = Path(step_path)
    if not step_path.exists():
        raise FileNotFoundError(f"STEP file not found: {step_path}")

    mat = resolve_material(material)
    E_eff, nu, yield_eff, rho_eff, norm_dir = _effective_material_props(mat, infill_percent, layer_direction)

    eff_fixed = fixed_faces if fixed_faces else [{"selector": "min_x"}]
    eff_loads = loads if loads else [{"type": "force", "selector": "max_x", "vector_N": [0.0, 0.0, -50.0]}]

    req_backend = (backend or "auto").strip().lower()
    raw: dict[str, Any]

    if req_backend == "cad":
        raw = _run_cad_step_solve(step_path, mat, E_eff, nu, yield_eff, rho_eff, eff_fixed, eff_loads)
    elif req_backend == "calculix":
        if not shutil.which("ccx"):
            raise RuntimeError("CalculiX ('ccx') is not installed on PATH.")
        # If CalculiX is explicitly requested and installed, delegate via cad step solve which writes/runs ccx.inp.
        raw = _run_cad_step_solve(step_path, mat, E_eff, nu, yield_eff, rho_eff, eff_fixed, eff_loads)
        raw["backend"] = "calculix"
    elif req_backend == "scikit-fem":
        raw = _solve_with_skfem(step_path, E_eff, nu, rho_eff, eff_fixed, eff_loads)
    else:
        # backend == "auto": prefer fast local gmsh + scikit-fem ElementTetP2 (zero network downloads).
        raw = _solve_with_skfem(step_path, E_eff, nu, rho_eff, eff_fixed, eff_loads)

    peak_vm = float(raw["peakVonMisesMPa"])
    max_disp = float(raw["maxDeflectionMm"])
    safety_factor = (yield_eff / peak_vm) if peak_vm > 1e-6 else 999.0

    hand_calc = _compute_hand_calc(
        raw["bmin"],
        raw["bmax"],
        E_eff,
        eff_fixed,
        eff_loads,
        peak_vm,
        max_disp,
        bool(raw.get("has_hole", False)),
    )

    return {
        "backend": raw["backend"],
        "partId": str(part_id),
        "material": mat["name"],
        "infillPercent": round(float(max(5.0, min(100.0, infill_percent))), 1),
        "layerDirection": norm_dir,
        "peakVonMisesMPa": round(peak_vm, 3),
        "yieldMPa": round(float(mat["yield"]), 3),
        "effectiveYieldMPa": round(yield_eff, 3),
        "safetyFactor": round(min(safety_factor, 999.0), 3),
        "maxDeflectionMm": round(max_disp, 4),
        "peakLocation": raw["peakLocation"],
        "handCalc": hand_calc,
        "mesh": raw["mesh"],
        "disclaimer": MANDATORY_DISCLAIMER,
    }
