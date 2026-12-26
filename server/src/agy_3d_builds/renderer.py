"""Zero-OpenGL vectorized NumPy + Pillow Z-buffer Phong CAD renderer with crease edges."""

from __future__ import annotations

import io
import math
import os
import shutil
import subprocess
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont


def _hex_to_rgb(hex_color: str | None) -> np.ndarray:
    s = (hex_color or "#6E8FA8").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) != 6:
        return np.array([110.0, 143.0, 168.0], dtype=np.float32) / 255.0
    try:
        r = int(s[0:2], 16)
        g = int(s[2:4], 16)
        b = int(s[4:6], 16)
        return np.array([r, g, b], dtype=np.float32) / 255.0
    except ValueError:
        return np.array([110.0, 143.0, 168.0], dtype=np.float32) / 255.0


def _basis_from_view(eye_dir: np.ndarray, up_hint: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return orthonormal (right, up, forward_to_eye) basis in world coords."""
    fwd = np.asarray(eye_dir, dtype=np.float64)
    fwd /= max(np.linalg.norm(fwd), 1e-12)
    up = np.asarray(up_hint, dtype=np.float64)
    if abs(float(np.dot(fwd, up))) > 0.98:
        up = np.array([0.0, 1.0, 0.0], dtype=np.float64)
        if abs(float(np.dot(fwd, up))) > 0.98:
            up = np.array([1.0, 0.0, 0.0], dtype=np.float64)
    right = np.cross(up, fwd)
    right /= max(np.linalg.norm(right), 1e-12)
    true_up = np.cross(fwd, right)
    true_up /= max(np.linalg.norm(true_up), 1e-12)
    return right, true_up, fwd


def _extract_triangles_and_creases(
    parts: list[dict[str, Any]],
    crease_angle_deg: float = 25.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, list[tuple[np.ndarray, np.ndarray]]]:
    """Collect world-space triangles (N,3,3), face normals (N,3), colors (N,3), and crease segments."""
    all_tris: list[np.ndarray] = []
    all_colors: list[np.ndarray] = []
    creases: list[tuple[np.ndarray, np.ndarray]] = []
    cos_thresh = math.cos(math.radians(crease_angle_deg))

    for part in parts:
        if not part.get("visible", True):
            continue
        mesh = part.get("mesh") or {}
        pos_list = mesh.get("positions") or []
        idx_list = mesh.get("indices") or []
        if len(pos_list) < 9 or len(idx_list) < 3:
            continue

        verts = np.asarray(pos_list, dtype=np.float32).reshape(-1, 3)
        idx = np.asarray(idx_list, dtype=np.int32).reshape(-1, 3)
        if idx.max() >= len(verts) or idx.min() < 0:
            continue

        tris = verts[idx]  # (T, 3, 3)
        e1 = tris[:, 1] - tris[:, 0]
        e2 = tris[:, 2] - tris[:, 0]
        fn = np.cross(e1, e2)
        norms = np.linalg.norm(fn, axis=1, keepdims=True)
        valid = (norms[:, 0] > 1e-9)
        tris = tris[valid]
        fn = fn[valid] / np.maximum(norms[valid], 1e-12)
        if len(tris) == 0:
            continue

        rgb = _hex_to_rgb(part.get("color"))
        all_tris.append(tris)
        all_colors.append(np.broadcast_to(rgb, (len(tris), 3)).copy())

        # Compute crease edges via quantized vertex keys so flat/sharp faces match
        if len(tris) <= 25000:
            q = np.round(tris * 100.0).astype(np.int64)
            edge_map: dict[tuple[tuple[int, int, int], tuple[int, int, int]], list[tuple[int, np.ndarray, np.ndarray]]] = defaultdict(list)
            for ti in range(len(tris)):
                for a, b in ((0, 1), (1, 2), (2, 0)):
                    ka = (int(q[ti, a, 0]), int(q[ti, a, 1]), int(q[ti, a, 2]))
                    kb = (int(q[ti, b, 0]), int(q[ti, b, 1]), int(q[ti, b, 2]))
                    if ka == kb:
                        continue
                    key = (ka, kb) if ka < kb else (kb, ka)
                    edge_map[key].append((ti, tris[ti, a], tris[ti, b]))
            for entries in edge_map.values():
                if len(entries) == 1:
                    _, p0, p1 = entries[0]
                    creases.append((p0, p1))
                else:
                    n0 = fn[entries[0][0]]
                    is_crease = False
                    for t_other, _, _ in entries[1:]:
                        if float(np.dot(n0, fn[t_other])) < cos_thresh:
                            is_crease = True
                            break
                    if is_crease:
                        creases.append((entries[0][1], entries[0][2]))

    if not all_tris:
        empty3 = np.zeros((0, 3, 3), dtype=np.float32)
        return empty3, np.zeros((0, 3), dtype=np.float32), np.zeros((0, 3), dtype=np.float32), []

    tris_arr = np.concatenate(all_tris, axis=0)
    cols_arr = np.concatenate(all_colors, axis=0)
    e1 = tris_arr[:, 1] - tris_arr[:, 0]
    e2 = tris_arr[:, 2] - tris_arr[:, 0]
    fn_arr = np.cross(e1, e2)
    lens = np.linalg.norm(fn_arr, axis=1, keepdims=True)
    fn_arr = fn_arr / np.maximum(lens, 1e-12)
    return tris_arr, fn_arr, cols_arr, creases


def _render_view(
    tris: np.ndarray,
    face_normals: np.ndarray,
    face_colors: np.ndarray,
    creases: list[tuple[np.ndarray, np.ndarray]],
    eye_dir: np.ndarray,
    up_hint: np.ndarray,
    width: int = 640,
    height: int = 480,
    label: str = "",
    section_axis: str | None = None,
    section_pos: float | None = None,
    bg_rgb: tuple[int, int, int] = (244, 246, 249),
    cut_tint_rgb: tuple[float, float, float] = (0.88, 0.35, 0.28),
) -> Image.Image:
    """Render one orthographic shaded CAD view with Z-buffer Phong shading & hidden-line creases."""
    img_arr = np.empty((height, width, 3), dtype=np.uint8)
    img_arr[:, :] = bg_rgb
    if len(tris) == 0:
        img = Image.fromarray(img_arr, mode="RGB")
        _draw_label(img, label, width, height)
        return img

    # Optional section clipping (simple half-space filter keeping tris behind plane)
    if section_axis is not None and section_pos is not None:
        ax = {"x": 0, "y": 1, "z": 2}.get(section_axis.lower(), 1)
        centers = tris.mean(axis=1)[:, ax]
        keep = centers <= section_pos
        cut_band = np.abs(centers - section_pos) <= max(
            (tris[:, :, ax].max() - tris[:, :, ax].min()) * 0.025, 0.5
        )
        # Tint triangles near cut plane to visually highlight section wall
        face_colors = face_colors.copy()
        face_colors[cut_band] = np.array(cut_tint_rgb, dtype=np.float32)
        tris = tris[keep]
        face_normals = face_normals[keep]
        face_colors = face_colors[keep]
        if creases:
            creases = [
                (p0, p1)
                for p0, p1 in creases
                if p0[ax] <= section_pos and p1[ax] <= section_pos
            ]
        if len(tris) == 0:
            img = Image.fromarray(img_arr, mode="RGB")
            _draw_label(img, label, width, height)
            return img

    right, up, fwd = _basis_from_view(eye_dir, up_hint)
    pts = tris.reshape(-1, 3).astype(np.float64)
    center = 0.5 * (pts.min(axis=0) + pts.max(axis=0))
    shifted = tris.astype(np.float64) - center

    # Project onto camera frame
    x_cam = shifted @ right  # (T, 3)
    y_cam = shifted @ up
    z_cam = shifted @ fwd

    xmin, xmax = float(x_cam.min()), float(x_cam.max())
    ymin, ymax = float(y_cam.min()), float(y_cam.max())
    span_x = max(xmax - xmin, 1e-3)
    span_y = max(ymax - ymin, 1e-3)
    pad = 0.80
    scale = min((width * pad) / span_x, (height * pad) / span_y)
    cx_cam = 0.5 * (xmin + xmax)
    cy_cam = 0.5 * (ymin + ymax)

    px = (x_cam - cx_cam) * scale + width * 0.5
    py = height * 0.5 - (y_cam - cy_cam) * scale
    pz = z_cam

    # View-space normals for two-sided CAD Blinn-Phong lighting
    n_x = face_normals @ right
    n_y = face_normals @ up
    n_z = face_normals @ fwd
    n_cam = np.stack([n_x, n_y, n_z], axis=1).astype(np.float32)

    # Flip normal toward camera so open shells and cut interiors still shade cleanly
    flip = n_cam[:, 2] < 0.0
    n_shade = n_cam.copy()
    n_shade[flip] = -n_shade[flip]

    key = np.array([-0.42, 0.58, 0.70], dtype=np.float32)
    key /= np.linalg.norm(key)
    fill = np.array([0.60, -0.30, 0.74], dtype=np.float32)
    fill /= np.linalg.norm(fill)
    half_k = key + np.array([0.0, 0.0, 1.0], dtype=np.float32)
    half_k /= np.linalg.norm(half_k)

    diff_k = np.clip(n_shade @ key, 0.0, 1.0)
    diff_f = np.clip(n_shade @ fill, 0.0, 1.0)
    spec = np.clip(n_shade @ half_k, 0.0, 1.0) ** 28.0
    ambient = 0.28 + 0.06 * np.clip(n_shade[:, 1], -1.0, 1.0)

    shade_rgb = (
        face_colors * (ambient[:, None] + 0.62 * diff_k[:, None] + 0.22 * diff_f[:, None])
        + 0.22 * spec[:, None]
    )
    # Slight darkening on interior backfaces seen in section views
    shade_rgb[flip] *= 0.85
    shade_rgb = np.clip(shade_rgb * 255.0, 0.0, 255.0).astype(np.uint8)

    zbuf = np.full((height, width), -1e30, dtype=np.float32)
    cbuf = img_arr.copy()

    # Sub-pixel bounding-box Z-buffer rasterizer
    n_tris = len(tris)
    if n_tris > 40000:
        # Fast painter's sort fallback for ultra-dense imported meshes
        order = np.argsort(pz.mean(axis=1))
        img = Image.fromarray(cbuf, mode="RGB")
        draw = ImageDraw.Draw(img)
        for ti in order:
            pts2 = [
                (float(px[ti, 0]), float(py[ti, 0])),
                (float(px[ti, 1]), float(py[ti, 1])),
                (float(px[ti, 2]), float(py[ti, 2])),
            ]
            c = shade_rgb[ti]
            draw.polygon(pts2, fill=(int(c[0]), int(c[1]), int(c[2])))
        _draw_label(img, label, width, height)
        return img

    for ti in range(n_tris):
        x0, x1, x2 = float(px[ti, 0]), float(px[ti, 1]), float(px[ti, 2])
        y0, y1, y2 = float(py[ti, 0]), float(py[ti, 1]), float(py[ti, 2])
        area = (x1 - x0) * (y2 - y0) - (y1 - y0) * (x2 - x0)
        if abs(area) < 1e-4:
            continue

        min_x = max(0, int(math.floor(min(x0, x1, x2))))
        max_x = min(width - 1, int(math.ceil(max(x0, x1, x2))))
        min_y = max(0, int(math.floor(min(y0, y1, y2))))
        max_y = min(height - 1, int(math.ceil(max(y0, y1, y2))))
        if min_x > max_x or min_y > max_y:
            continue

        inv_area = 1.0 / area
        xs = np.arange(min_x, max_x + 1, dtype=np.float32) + 0.5
        ys = np.arange(min_y, max_y + 1, dtype=np.float32) + 0.5
        gx = xs[None, :]
        gy = ys[:, None]

        w0 = ((x1 - gx) * (y2 - gy) - (y1 - gy) * (x2 - gx)) * inv_area
        w1 = ((x2 - gx) * (y0 - gy) - (y2 - gy) * (x0 - gx)) * inv_area
        w2 = 1.0 - w0 - w1
        inside = (w0 >= -1e-4) & (w1 >= -1e-4) & (w2 >= -1e-4)
        if not inside.any():
            continue

        z0, z1, z2 = float(pz[ti, 0]), float(pz[ti, 1]), float(pz[ti, 2])
        z_interp = w0 * z0 + w1 * z1 + w2 * z2

        sub_z = zbuf[min_y : max_y + 1, min_x : max_x + 1]
        mask = inside & (z_interp > sub_z)
        if mask.any():
            sub_z[mask] = z_interp[mask]
            sub_c = cbuf[min_y : max_y + 1, min_x : max_x + 1]
            sub_c[mask] = shade_rgb[ti]

    # Crease edges with Z-buffer visibility check for crisp hidden-line removal
    z_span = max(float(pz.max() - pz.min()), 1.0)
    z_eps = z_span * 0.0045
    edge_col = np.array([30, 41, 59], dtype=np.uint8)
    for p0, p1 in creases:
        q0 = p0.astype(np.float64) - center
        q1 = p1.astype(np.float64) - center
        ex0 = (float(np.dot(q0, right)) - cx_cam) * scale + width * 0.5
        ey0 = height * 0.5 - (float(np.dot(q0, up)) - cy_cam) * scale
        ez0 = float(np.dot(q0, fwd))
        ex1 = (float(np.dot(q1, right)) - cx_cam) * scale + width * 0.5
        ey1 = height * 0.5 - (float(np.dot(q1, up)) - cy_cam) * scale
        ez1 = float(np.dot(q1, fwd))
        steps = int(max(abs(ex1 - ex0), abs(ey1 - ey0))) + 1
        if steps < 2:
            continue
        steps = min(steps, 1200)
        ts = np.linspace(0.0, 1.0, steps, dtype=np.float32)
        ix = np.rint(ex0 + (ex1 - ex0) * ts).astype(np.int32)
        iy = np.rint(ey0 + (ey1 - ey0) * ts).astype(np.int32)
        iz = (ez0 + (ez1 - ez0) * ts) + z_eps
        valid = (ix >= 0) & (ix < width) & (iy >= 0) & (iy < height)
        ix, iy, iz = ix[valid], iy[valid], iz[valid]
        vis = iz >= zbuf[iy, ix]
        cbuf[iy[vis], ix[vis]] = edge_col

    img = Image.fromarray(cbuf, mode="RGB")
    _draw_label(img, label, width, height)
    return img


def _draw_label(img: Image.Image, label: str, width: int, height: int) -> None:
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 0, width - 1, height - 1], outline=(209, 217, 226), width=1)
    if not label:
        return
    try:
        font = ImageFont.load_default(size=14)
    except TypeError:
        font = ImageFont.load_default()
    pad_x, pad_y = 10, 8
    bbox = draw.textbbox((pad_x, pad_y), label, font=font)
    draw.rounded_rectangle(
        [bbox[0] - 5, bbox[1] - 3, bbox[2] + 6, bbox[3] + 3],
        radius=4,
        fill=(255, 255, 255),
        outline=(203, 213, 225),
    )
    draw.text((pad_x, pad_y), label, fill=(15, 23, 42), font=font)


def _encode_optimized_png(img: Image.Image, max_bytes: int = 150_000) -> bytes:
    """Encode PIL image as optimized PNG keeping comfortably below max_bytes."""
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True, compress_level=9)
    data = buf.getvalue()
    if len(data) <= max_bytes:
        return data
    # Quantize to adaptive 256-color palette — crisp for CAD shaders and tiny in size
    for colors in (256, 128, 64):
        q = img.quantize(colors=colors, method=Image.Quantize.FASTOCTREE)
        buf = io.BytesIO()
        q.save(buf, format="PNG", optimize=True, compress_level=9)
        data = buf.getvalue()
        if len(data) <= max_bytes:
            return data
    return data


def render_4view_sheet(
    parts: list[dict[str, Any]],
    out_path: Path | None = None,
    size: tuple[int, int] = (1280, 960),
    max_bytes: int = 150_000,
) -> bytes:
    """Render a 1280x960 4-view quad sheet (ISO, FRONT, TOP, RIGHT) as optimized PNG bytes."""
    tris, fn, cols, creases = _extract_triangles_and_creases(parts, crease_angle_deg=25.0)
    w, h = size[0] // 2, size[1] // 2

    iso = _render_view(
        tris, fn, cols, creases,
        eye_dir=np.array([1.0, -1.0, 0.85]),
        up_hint=np.array([0.0, 0.0, 1.0]),
        width=w, height=h, label="ISO",
    )
    front = _render_view(
        tris, fn, cols, creases,
        eye_dir=np.array([0.0, -1.0, 0.0]),
        up_hint=np.array([0.0, 0.0, 1.0]),
        width=w, height=h, label="FRONT (-Y)",
    )
    top = _render_view(
        tris, fn, cols, creases,
        eye_dir=np.array([0.0, 0.0, 1.0]),
        up_hint=np.array([0.0, 1.0, 0.0]),
        width=w, height=h, label="TOP (+Z)",
    )
    right = _render_view(
        tris, fn, cols, creases,
        eye_dir=np.array([1.0, 0.0, 0.0]),
        up_hint=np.array([0.0, 0.0, 1.0]),
        width=w, height=h, label="RIGHT (+X)",
    )

    sheet = Image.new("RGB", (w * 2, h * 2), (244, 246, 249))
    sheet.paste(iso, (0, 0))
    sheet.paste(front, (w, 0))
    sheet.paste(top, (0, h))
    sheet.paste(right, (w, h))

    data = _encode_optimized_png(sheet, max_bytes=max_bytes)
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(data)
    return data


def render_section_view(
    parts: list[dict[str, Any]],
    out_path: Path | None = None,
    axis: str = "y",
    position: float | None = None,
    size: tuple[int, int] = (960, 720),
    max_bytes: int = 150_000,
) -> bytes:
    """Render a cross-section PNG clipped at axis=position (default center)."""
    tris, fn, cols, creases = _extract_triangles_and_creases(parts, crease_angle_deg=25.0)
    if len(tris) > 0 and position is None:
        ax = {"x": 0, "y": 1, "z": 2}.get(axis.lower(), 1)
        position = float(0.5 * (tris[:, :, ax].min() + tris[:, :, ax].max()))
    elif position is None:
        position = 0.0

    eye_map = {
        "x": np.array([1.0, -0.25, 0.2]),
        "y": np.array([0.25, 1.0, 0.2]),
        "z": np.array([0.2, -0.2, 1.0]),
    }
    img = _render_view(
        tris,
        fn,
        cols,
        creases,
        eye_dir=eye_map.get(axis.lower(), eye_map["y"]),
        up_hint=np.array([0.0, 0.0, 1.0]),
        width=size[0],
        height=size[1],
        label=f"SECTION {axis.upper()} = {position:.1f} mm",
        section_axis=axis,
        section_pos=position,
    )
    data = _encode_optimized_png(img, max_bytes=max_bytes)
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(data)
    return data


def try_cad_cli_snapshot(step_path: Path, out_path: Path, camera: str = "iso") -> bool:
    """Optionally delegate snapshot to `cad step snapshot` with DO_NOT_TRACK=1."""
    cad_bin = shutil.which("cad")
    if not cad_bin or not step_path.is_file():
        return False
    env = os.environ.copy()
    env["DO_NOT_TRACK"] = "1"
    try:
        res = subprocess.run(
            [cad_bin, "step", "snapshot", str(step_path), str(out_path), "--camera", camera],
            env=env,
            capture_output=True,
            text=True,
            timeout=25,
            check=False,
        )
        return res.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 256
    except Exception:
        return False
