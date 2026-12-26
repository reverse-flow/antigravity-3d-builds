"""3D print bed presets, auto-flat orientation heuristic, and 2D MaxRects nesting."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np
import trimesh

# 28+ built-in FDM printer presets (bed dimensions in mm: [X, Y, Z]).
PRINTER_PRESETS: list[dict[str, Any]] = [
    {"id": "bambu_a1_mini", "name": "Bambu Lab A1 Mini", "brand": "Bambu Lab", "bedSizeMm": [180.0, 180.0, 180.0], "speedFactor": 1.35, "enclosure": False},
    {"id": "bambu_a1", "name": "Bambu Lab A1", "brand": "Bambu Lab", "bedSizeMm": [256.0, 256.0, 256.0], "speedFactor": 1.35, "enclosure": False},
    {"id": "bambu_p1p", "name": "Bambu Lab P1P", "brand": "Bambu Lab", "bedSizeMm": [256.0, 256.0, 256.0], "speedFactor": 1.45, "enclosure": False},
    {"id": "bambu_p1s", "name": "Bambu Lab P1S", "brand": "Bambu Lab", "bedSizeMm": [256.0, 256.0, 256.0], "speedFactor": 1.45, "enclosure": True},
    {"id": "bambu_x1c", "name": "Bambu Lab X1 Carbon", "brand": "Bambu Lab", "bedSizeMm": [256.0, 256.0, 256.0], "speedFactor": 1.50, "enclosure": True},
    {"id": "bambu_x1e", "name": "Bambu Lab X1E", "brand": "Bambu Lab", "bedSizeMm": [256.0, 256.0, 256.0], "speedFactor": 1.50, "enclosure": True},
    {"id": "bambu_h2d", "name": "Bambu Lab H2D", "brand": "Bambu Lab", "bedSizeMm": [350.0, 320.0, 325.0], "speedFactor": 1.55, "enclosure": True},
    {"id": "prusa_mini", "name": "Prusa MINI+", "brand": "Prusa", "bedSizeMm": [180.0, 180.0, 180.0], "speedFactor": 1.0, "enclosure": False},
    {"id": "prusa_mk4s", "name": "Prusa MK4S", "brand": "Prusa", "bedSizeMm": [250.0, 210.0, 220.0], "speedFactor": 1.25, "enclosure": False},
    {"id": "prusa_core_one", "name": "Prusa CORE One", "brand": "Prusa", "bedSizeMm": [250.0, 220.0, 270.0], "speedFactor": 1.35, "enclosure": True},
    {"id": "prusa_xl", "name": "Prusa XL", "brand": "Prusa", "bedSizeMm": [360.0, 360.0, 360.0], "speedFactor": 1.25, "enclosure": False},
    {"id": "creality_ender3_v3", "name": "Creality Ender-3 V3", "brand": "Creality", "bedSizeMm": [220.0, 220.0, 250.0], "speedFactor": 1.15, "enclosure": False},
    {"id": "creality_k1", "name": "Creality K1", "brand": "Creality", "bedSizeMm": [220.0, 220.0, 250.0], "speedFactor": 1.40, "enclosure": True},
    {"id": "creality_k1_max", "name": "Creality K1 Max", "brand": "Creality", "bedSizeMm": [300.0, 300.0, 300.0], "speedFactor": 1.40, "enclosure": True},
    {"id": "creality_k2_plus", "name": "Creality K2 Plus", "brand": "Creality", "bedSizeMm": [350.0, 350.0, 350.0], "speedFactor": 1.45, "enclosure": True},
    {"id": "voron_v02", "name": "Voron V0.2", "brand": "Voron", "bedSizeMm": [120.0, 120.0, 120.0], "speedFactor": 1.50, "enclosure": True},
    {"id": "voron_24_250", "name": "Voron 2.4 (250)", "brand": "Voron", "bedSizeMm": [250.0, 250.0, 250.0], "speedFactor": 1.45, "enclosure": True},
    {"id": "voron_24_300", "name": "Voron 2.4 (300)", "brand": "Voron", "bedSizeMm": [300.0, 300.0, 280.0], "speedFactor": 1.45, "enclosure": True},
    {"id": "voron_24_350", "name": "Voron 2.4 (350)", "brand": "Voron", "bedSizeMm": [350.0, 350.0, 330.0], "speedFactor": 1.40, "enclosure": True},
    {"id": "elegoo_neptune4", "name": "Elegoo Neptune 4", "brand": "Elegoo", "bedSizeMm": [225.0, 225.0, 265.0], "speedFactor": 1.25, "enclosure": False},
    {"id": "elegoo_centauri_carbon", "name": "Elegoo Centauri Carbon", "brand": "Elegoo", "bedSizeMm": [256.0, 256.0, 256.0], "speedFactor": 1.45, "enclosure": True},
    {"id": "anycubic_kobra3", "name": "Anycubic Kobra 3", "brand": "Anycubic", "bedSizeMm": [250.0, 250.0, 260.0], "speedFactor": 1.30, "enclosure": False},
    {"id": "qidi_plus4", "name": "Qidi Plus4", "brand": "Qidi", "bedSizeMm": [305.0, 305.0, 280.0], "speedFactor": 1.40, "enclosure": True},
    {"id": "flashforge_ad5m", "name": "FlashForge Adventurer 5M", "brand": "FlashForge", "bedSizeMm": [220.0, 220.0, 220.0], "speedFactor": 1.40, "enclosure": False},
    {"id": "ultimaker_s5", "name": "UltiMaker S5", "brand": "UltiMaker", "bedSizeMm": [330.0, 240.0, 300.0], "speedFactor": 0.90, "enclosure": True},
    {"id": "sovol_sv08", "name": "Sovol SV08", "brand": "Sovol", "bedSizeMm": [350.0, 350.0, 345.0], "speedFactor": 1.35, "enclosure": False},
    {"id": "ratrig_vcore4", "name": "RatRig V-Core 4 (400)", "brand": "RatRig", "bedSizeMm": [400.0, 400.0, 400.0], "speedFactor": 1.45, "enclosure": True},
    {"id": "custom", "name": "Custom Printer", "brand": "Custom", "bedSizeMm": [220.0, 220.0, 220.0], "speedFactor": 1.0, "enclosure": False},
]

_PRINTER_MAP: dict[str, dict[str, Any]] = {p["id"]: p for p in PRINTER_PRESETS}

# Default densities (g/cm^3) for filament/material mass estimation.
_MATERIAL_DENSITY_G_CM3: dict[str, float] = {
    "pla": 1.24,
    "petg": 1.27,
    "abs": 1.04,
    "asa": 1.07,
    "nylon": 1.01,
    "pa12": 1.01,
    "tpu": 1.21,
    "pc": 1.20,
    "default": 1.24,
}


def list_printers() -> list[dict]:
    """Return all built-in printer presets."""
    return [
        {
            "id": p["id"],
            "name": p["name"],
            "brand": p["brand"],
            "bedSizeMm": list(p["bedSizeMm"]),
            "speedFactor": p["speedFactor"],
            "enclosure": p["enclosure"],
        }
        for p in PRINTER_PRESETS
    ]


def _get_printer(printer_id: str) -> dict[str, Any]:
    key = (printer_id or "bambu_a1").strip().lower().replace("-", "_").replace(" ", "_")
    if key in _PRINTER_MAP:
        return _PRINTER_MAP[key]
    return _PRINTER_MAP["bambu_a1"]


def _rotation_matrix_to_align(src: np.ndarray, dst: np.ndarray) -> np.ndarray:
    """Return a 3x3 proper rotation matrix R such that R @ src == dst."""
    a = np.asarray(src, dtype=float)
    b = np.asarray(dst, dtype=float)
    na, nb = np.linalg.norm(a), np.linalg.norm(b)
    if na < 1e-12 or nb < 1e-12:
        return np.eye(3)
    a = a / na
    b = b / nb
    dot = float(np.clip(np.dot(a, b), -1.0, 1.0))
    if dot > 1.0 - 1e-9:
        return np.eye(3)
    if dot < -1.0 + 1e-9:
        # 180° flip about an axis orthogonal to a.
        ref = np.array([1.0, 0.0, 0.0]) if abs(a[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
        axis = np.cross(a, ref)
        axis /= np.linalg.norm(axis)
        K = np.array([[0.0, -axis[2], axis[1]], [axis[2], 0.0, -axis[0]], [-axis[1], axis[0], 0.0]])
        return np.eye(3) + 2.0 * (K @ K)
    v = np.cross(a, b)
    s = np.linalg.norm(v)
    K = np.array([[0.0, -v[2], v[1]], [v[2], 0.0, -v[0]], [-v[1], v[0], 0.0]])
    return np.eye(3) + K + (K @ K) * ((1.0 - dot) / (s * s))


def _matrix_to_euler_xyz_deg(R: np.ndarray) -> list[float]:
    """Convert a 3x3 rotation matrix to extrinsic XYZ Euler angles in degrees."""
    sy = math.sqrt(float(R[0, 0] * R[0, 0] + R[1, 0] * R[1, 0]))
    singular = sy < 1e-6
    if not singular:
        x = math.atan2(float(R[2, 1]), float(R[2, 2]))
        y = math.atan2(float(-R[2, 0]), sy)
        z = math.atan2(float(R[1, 0]), float(R[0, 0]))
    else:
        x = math.atan2(float(-R[1, 2]), float(R[1, 1]))
        y = math.atan2(float(-R[2, 0]), sy)
        z = 0.0
    return [math.degrees(x), math.degrees(y), math.degrees(z)]


def _overhang_fraction(
    normals: np.ndarray,
    areas: np.ndarray,
    z_coords: np.ndarray,
    z_min: float,
    angle_deg: float = 45.0,
) -> float:
    """Compute fraction of total surface area facing downward beyond overhang angle (ignoring bed contact)."""
    total = float(np.sum(areas))
    if total <= 1e-9:
        return 0.0
    # Downward faces have normal.z < -cos(90° - angle_deg) == -sin(angle_deg).
    threshold = -math.sin(math.radians(angle_deg))
    # Ignore faces lying flat on the build plate (within 0.15 mm of z_min).
    not_on_bed = z_coords > (z_min + 0.15)
    overhang_mask = (normals[:, 2] < threshold) & not_on_bed
    return float(np.sum(areas[overhang_mask]) / total)


def _bed_contact_area(
    normals: np.ndarray,
    areas: np.ndarray,
    z_coords: np.ndarray,
    z_min: float,
) -> float:
    """Total area of nearly-flat downward faces resting on z = z_min."""
    on_bed = (normals[:, 2] < -0.985) & (z_coords <= z_min + 0.25)
    return float(np.sum(areas[on_bed]))


def _choose_auto_orientation(mesh: trimesh.Trimesh) -> tuple[np.ndarray, float]:
    """Evaluate convex-hull and canonical face normals to pick the best flat-on-bed orientation.

    Returns ``(rotation_3x3, overhang_pct)``.
    """
    normals = np.asarray(mesh.face_normals, dtype=float)
    areas = np.asarray(mesh.area_faces, dtype=float)
    centers = np.asarray(mesh.triangles_center, dtype=float)
    total_area = float(np.sum(areas))
    if len(normals) == 0 or total_area <= 1e-9:
        return np.eye(3), 0.0

    # Candidate downward directions: 6 cardinal axes + largest clustered convex-hull normals.
    candidates: list[np.ndarray] = [
        np.array([0.0, 0.0, -1.0]),
        np.array([0.0, 0.0, 1.0]),
        np.array([1.0, 0.0, 0.0]),
        np.array([-1.0, 0.0, 0.0]),
        np.array([0.0, 1.0, 0.0]),
        np.array([0.0, -1.0, 0.0]),
    ]

    try:
        hull = mesh.convex_hull
        h_normals = np.asarray(hull.face_normals, dtype=float)
        h_areas = np.asarray(hull.area_faces, dtype=float)
        # Cluster hull normals by rounding to 2 decimals.
        buckets: dict[tuple[float, float, float], tuple[float, np.ndarray]] = {}
        for n, a in zip(h_normals, h_areas):
            key = (round(float(n[0]), 2), round(float(n[1]), 2), round(float(n[2]), 2))
            if key in buckets:
                prev_a, prev_sum = buckets[key]
                buckets[key] = (prev_a + float(a), prev_sum + n * float(a))
            else:
                buckets[key] = (float(a), n * float(a))
        top_clusters = sorted(buckets.values(), key=lambda x: x[0], reverse=True)[:12]
        for _, weighted_n in top_clusters:
            norm = np.linalg.norm(weighted_n)
            if norm > 1e-9:
                u = weighted_n / norm
                if all(float(np.dot(u, c)) < 0.995 for c in candidates):
                    candidates.append(u)
    except Exception:
        pass

    verts = np.asarray(mesh.vertices, dtype=float)
    down = np.array([0.0, 0.0, -1.0])

    best_score = -1e18
    best_R = np.eye(3)
    best_oh = 0.0

    for idx, n in enumerate(candidates):
        R = _rotation_matrix_to_align(n, down)
        r_verts = verts @ R.T
        z_min = float(np.min(r_verts[:, 2]))
        z_max = float(np.max(r_verts[:, 2]))
        height = max(z_max - z_min, 1e-6)
        r_normals = normals @ R.T
        r_centers_z = centers @ R[2, :]

        contact = _bed_contact_area(r_normals, areas, r_centers_z, z_min)
        oh_frac = _overhang_fraction(r_normals, areas, r_centers_z, z_min, angle_deg=45.0)
        contact_frac = contact / total_area
        xy_span = max(
            float(np.max(r_verts[:, 0]) - np.min(r_verts[:, 0])),
            float(np.max(r_verts[:, 1]) - np.min(r_verts[:, 1])),
            1e-6,
        )
        stability = min(xy_span / height, 5.0) * 0.05
        # Slightly prefer current orientation (idx == 0) on near-ties so CAD-designed Z-up parts stay upright.
        identity_bonus = 0.04 if idx == 0 else 0.0
        score = contact_frac * 2.2 - oh_frac * 2.8 + stability + identity_bonus

        if score > best_score:
            best_score = score
            best_R = R
            best_oh = oh_frac * 100.0

    return best_R, best_oh


def _rotate_z(deg: float) -> np.ndarray:
    rad = math.radians(deg)
    c, s = math.cos(rad), math.sin(rad)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])


@dataclass
class _Rect:
    x: float
    y: float
    w: float
    h: float


class _MaxRectsPacker:
    """2D MaxRects bin packer using Best Short Side Fit (BSSF) with 90° rotation."""

    def __init__(self, width: float, height: float) -> None:
        self.width = float(width)
        self.height = float(height)
        self.free_rects: list[_Rect] = [_Rect(0.0, 0.0, self.width, self.height)]

    def insert(self, w: float, h: float) -> tuple[float, float, bool] | None:
        best_score1 = float("inf")
        best_score2 = float("inf")
        best_rect: _Rect | None = None
        best_rot = False

        for r in self.free_rects:
            # Unrotated.
            if r.w >= w - 1e-6 and r.h >= h - 1e-6:
                leftover_h = abs(r.w - w)
                leftover_v = abs(r.h - h)
                short_side = min(leftover_h, leftover_v)
                long_side = max(leftover_h, leftover_v)
                if short_side < best_score1 or (short_side == best_score1 and long_side < best_score2):
                    best_score1, best_score2 = short_side, long_side
                    best_rect = _Rect(r.x, r.y, w, h)
                    best_rot = False
            # 90° rotated.
            if abs(w - h) > 1e-4 and r.w >= h - 1e-6 and r.h >= w - 1e-6:
                leftover_h = abs(r.w - h)
                leftover_v = abs(r.h - w)
                short_side = min(leftover_h, leftover_v)
                long_side = max(leftover_h, leftover_v)
                if short_side < best_score1 or (short_side == best_score1 and long_side < best_score2):
                    best_score1, best_score2 = short_side, long_side
                    best_rect = _Rect(r.x, r.y, h, w)
                    best_rot = True

        if best_rect is None:
            return None

        self._split_free_rects(best_rect)
        self._prune_free_rects()
        return best_rect.x, best_rect.y, best_rot

    def _split_free_rects(self, placed: _Rect) -> None:
        eps = 1e-6
        new_free: list[_Rect] = []
        for r in self.free_rects:
            if (
                placed.x >= r.x + r.w - eps
                or placed.x + placed.w <= r.x + eps
                or placed.y >= r.y + r.h - eps
                or placed.y + placed.h <= r.y + eps
            ):
                new_free.append(r)
                continue
            if placed.x > r.x + eps:
                new_free.append(_Rect(r.x, r.y, placed.x - r.x, r.h))
            if placed.x + placed.w < r.x + r.w - eps:
                nx = placed.x + placed.w
                new_free.append(_Rect(nx, r.y, r.x + r.w - nx, r.h))
            if placed.y > r.y + eps:
                new_free.append(_Rect(r.x, r.y, r.w, placed.y - r.y))
            if placed.y + placed.h < r.y + r.h - eps:
                ny = placed.y + placed.h
                new_free.append(_Rect(r.x, ny, r.w, r.y + r.h - ny))
        self.free_rects = new_free

    def _prune_free_rects(self) -> None:
        eps = 1e-6
        pruned: list[_Rect] = []
        for i, a in enumerate(self.free_rects):
            contained = False
            for j, b in enumerate(self.free_rects):
                if i == j:
                    continue
                if (
                    a.x >= b.x - eps
                    and a.y >= b.y - eps
                    and a.x + a.w <= b.x + b.w + eps
                    and a.y + a.h <= b.y + b.h + eps
                ):
                    contained = True
                    break
            if not contained:
                pruned.append(a)
        self.free_rects = pruned


def _density_for_part(material: str | None) -> float:
    mat = (material or "PLA").lower()
    for key, val in _MATERIAL_DENSITY_G_CM3.items():
        if key in mat:
            return val
    return _MATERIAL_DENSITY_G_CM3["default"]


def pack_print_bed(
    parts_data: list[dict],
    meshes: dict[str, trimesh.Trimesh],
    printer_id: str = "bambu_a1",
    auto_orient: bool = True,
    gap_mm: float = 6.0,
) -> dict:
    """Orient and nest parts onto a 3D printer build plate using 2D MaxRects.

    Returns a ``PrintBedLayout``-compatible dict:
    ``{printerId, printerName, bedSizeMm, fits, placements, estimatedFilamentG, estimatedMinutes, warnings}``.
    Each placement includes ``{partId, position, rotationDeg, overhangPct, bboxMm}`` where
    ``position`` translates the rotated mesh's minimum Z to ``0.0`` and centers its XY footprint
    in bed coordinates (origin at bed center ``[0, 0, 0]``).
    """
    printer = _get_printer(printer_id)
    bed_x, bed_y, bed_z = [float(v) for v in printer["bedSizeMm"]]
    speed_factor = float(printer.get("speedFactor", 1.0))
    gap = max(0.0, float(gap_mm))
    warnings: list[str] = []

    items: list[dict[str, Any]] = []
    total_volume_mm3 = 0.0
    total_filament_g = 0.0
    max_height_mm = 0.0

    for part in parts_data:
        if part.get("visible") is False:
            continue
        pid = str(part.get("id") or part.get("name") or "part")
        mesh = meshes.get(pid)
        if mesh is None or len(mesh.vertices) == 0:
            warnings.append(f"Part '{pid}' has no mesh and was skipped.")
            continue

        if auto_orient:
            R_orient, oh_pct = _choose_auto_orientation(mesh)
        else:
            R_orient = np.eye(3)
            verts_raw = np.asarray(mesh.vertices, dtype=float)
            oh_pct = (
                _overhang_fraction(
                    np.asarray(mesh.face_normals, dtype=float),
                    np.asarray(mesh.area_faces, dtype=float),
                    np.asarray(mesh.triangles_center, dtype=float)[:, 2],
                    float(np.min(verts_raw[:, 2])),
                )
                * 100.0
            )

        r_verts = np.asarray(mesh.vertices, dtype=float) @ R_orient.T
        vmin = np.min(r_verts, axis=0)
        vmax = np.max(r_verts, axis=0)
        size = vmax - vmin

        vol_mm3 = float(abs(mesh.volume)) if mesh.is_watertight else float(part.get("volumeMm3") or 0.0)
        if vol_mm3 <= 0.0:
            vol_mm3 = float(size[0] * size[1] * size[2] * 0.4)
        total_volume_mm3 += vol_mm3

        # Effective extruded volume model: 35% shell/infill bulk + support allowance if overhang > 12%.
        effective_vol_cm3 = (vol_mm3 / 1000.0) * 0.48
        if oh_pct > 12.0:
            effective_vol_cm3 *= 1.0 + min((oh_pct - 12.0) / 100.0, 0.35)
        density = _density_for_part(part.get("material"))
        total_filament_g += effective_vol_cm3 * density

        items.append(
            {
                "partId": pid,
                "name": str(part.get("name") or pid),
                "R_orient": R_orient,
                "w": float(size[0]),
                "d": float(size[1]),
                "h": float(size[2]),
                "oh_pct": round(oh_pct, 2),
                "vmin": vmin,
                "vmax": vmax,
            }
        )

    # Sort largest footprint / longest side first for tighter MaxRects packing.
    items.sort(key=lambda it: (max(it["w"], it["d"]), it["w"] * it["d"]), reverse=True)

    # Pack against full bed dimensions so a single part <= bed_x / bed_y still fits.
    packer = _MaxRectsPacker(bed_x, bed_y)

    placements: list[dict[str, Any]] = []
    fitted_records: list[dict[str, Any]] = []
    overflow_records: list[dict[str, Any]] = []
    fits = True
    overflow_x = 0.0

    for item in items:
        pw = item["w"] + gap
        pd = item["d"] + gap
        res = packer.insert(pw, pd)
        if res is None:
            # Try without trailing gap on the last edge when tight.
            res = packer.insert(item["w"], item["d"])
            used_gap = 0.0
        else:
            used_gap = gap

        if res is None:
            fits = False
            warnings.append(
                f"Part '{item['name']}' ({item['w']:.1f}×{item['d']:.1f}×{item['h']:.1f} mm) does not fit on {printer['name']} ({bed_x:.0f}×{bed_y:.0f}×{bed_z:.0f} mm)."
            )
            px = bed_x / 2.0 + gap + overflow_x + item["w"] / 2.0
            py = 0.0
            overflow_x += item["w"] + gap
            overflow_records.append(
                {"item": item, "rot_z": False, "px": px, "py": py}
            )
        else:
            rx, ry, rot_z = res
            eff_w = item["d"] if rot_z else item["w"]
            eff_d = item["w"] if rot_z else item["d"]
            x0 = rx
            y0 = ry
            fitted_records.append(
                {
                    "item": item,
                    "rot_z": rot_z,
                    "x0": x0,
                    "y0": y0,
                    "x1": x0 + eff_w,
                    "y1": y0 + eff_d,
                    "eff_w": eff_w,
                    "eff_d": eff_d,
                }
            )

    # Center all fitted parts as a group symmetrically at (0, 0) on the print bed.
    ordered_records: list[dict[str, Any]] = []
    if fitted_records:
        grp_min_x = min(r["x0"] for r in fitted_records)
        grp_max_x = max(r["x1"] for r in fitted_records)
        grp_min_y = min(r["y0"] for r in fitted_records)
        grp_max_y = max(r["y1"] for r in fitted_records)
        cx_grp = (grp_min_x + grp_max_x) * 0.5
        cy_grp = (grp_min_y + grp_max_y) * 0.5
        for r in fitted_records:
            ordered_records.append(
                {
                    "item": r["item"],
                    "rot_z": r["rot_z"],
                    "px": (r["x0"] + r["eff_w"] * 0.5) - cx_grp,
                    "py": (r["y0"] + r["eff_d"] * 0.5) - cy_grp,
                }
            )
    ordered_records.extend(overflow_records)

    for rec in ordered_records:
        item = rec["item"]
        rot_z = rec["rot_z"]
        px = rec["px"]
        py = rec["py"]

        R_total = _rotate_z(90.0) @ item["R_orient"] if rot_z else item["R_orient"]
        # Recompute rotated mesh bounds to guarantee z_min == 0.0 exactly.
        mesh = meshes[item["partId"]]
        r_verts = np.asarray(mesh.vertices, dtype=float) @ R_total.T
        r_min = np.min(r_verts, axis=0)
        r_max = np.max(r_verts, axis=0)
        r_center_xy = (r_min[:2] + r_max[:2]) / 2.0

        # Translation vector t such that (R_total @ p + t) sits centered at (px, py) with z_min == 0.
        pos = [
            round(float(px - r_center_xy[0]), 4),
            round(float(py - r_center_xy[1]), 4),
            round(float(-r_min[2]), 4),
        ]
        rot_deg = [round(a, 3) for a in _matrix_to_euler_xyz_deg(R_total)]

        # Placed world-space bounding box (helpful for UI & overlap checks).
        world_min = [round(float(r_min[i] + pos[i]), 3) for i in range(3)]
        world_max = [round(float(r_max[i] + pos[i]), 3) for i in range(3)]

        height_mm = float(r_max[2] - r_min[2])
        max_height_mm = max(max_height_mm, height_mm)
        if height_mm > bed_z + 1e-3:
            fits = False
            warnings.append(
                f"Part '{item['name']}' height {height_mm:.1f} mm exceeds {printer['name']} Z limit {bed_z:.0f} mm."
            )
        if item["oh_pct"] > 15.0:
            warnings.append(
                f"Part '{item['name']}' has {item['oh_pct']:.1f}% overhang area (>45°); consider tree supports."
            )

        placements.append(
            {
                "partId": item["partId"],
                "position": pos,
                "rotationDeg": rot_deg,
                "overhangPct": item["oh_pct"],
                "bboxMm": {"min": world_min, "max": world_max},
            }
        )

    # Estimate print time from effective volumetric flow (~8 mm^3/s baseline) + layer overhead.
    effective_mm3 = total_volume_mm3 * 0.48
    if any(p["overhangPct"] > 15.0 for p in placements):
        effective_mm3 *= 1.15
    flow_mm3_s = 8.0 * max(speed_factor, 0.3)
    layer_count = max_height_mm / 0.2
    est_seconds = (effective_mm3 / flow_mm3_s) + layer_count * 1.4 + 240.0 if placements else 0.0
    est_minutes = round(est_seconds / 60.0, 1)

    return {
        "printerId": printer["id"],
        "printerName": printer["name"],
        "bedSizeMm": [bed_x, bed_y, bed_z],
        "fits": fits,
        "placements": placements,
        "estimatedFilamentG": round(total_filament_g, 2),
        "estimatedMinutes": est_minutes,
        "warnings": warnings,
    }
