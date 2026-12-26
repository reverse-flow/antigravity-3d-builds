"""Shared fixtures and geometric test helpers for antigravity-3d-builds."""

from __future__ import annotations

import math
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SERVER_SRC = REPO_ROOT / "server" / "src"
if str(SERVER_SRC) not in sys.path:
    sys.path.insert(0, str(SERVER_SRC))

DEMO_HTML_PATH = Path(
    "/home/antigravity/.gemini/jetski/brain/"
    "v1/default/jetski_remote_agents_3p_devbox/"
    "b3f485a2-efe5-44bc-8534-da972dbc99a4/demo_3d_studio.html"
)


@pytest.fixture
def repo_root() -> Path:
    return REPO_ROOT


@pytest.fixture
def tmp_data_dir(tmp_path: Path) -> Path:
    d = tmp_path / "data"
    d.mkdir(parents=True, exist_ok=True)
    return d


@pytest.fixture
def tmp_workspace_dir(tmp_path: Path) -> Path:
    d = tmp_path / "workspace"
    d.mkdir(parents=True, exist_ok=True)
    return d


@pytest.fixture
def tmp_export_dir(tmp_path: Path) -> Path:
    d = tmp_path / "exports"
    d.mkdir(parents=True, exist_ok=True)
    return d


def make_cantilever_box(
    length_x: float = 100.0,
    width_y: float = 20.0,
    height_z: float = 6.0,
) -> Any:
    """Create a solid cantilever box with bottom-min corner at the origin.

    With load along Z, thickness along load axis is height_z (6 mm),
    so I = width_y * height_z^3 / 12 = 20 * 6^3 / 12 = 360 mm^4.
    """
    import build123d as bd

    with bd.BuildPart() as bp:
        with bd.Locations((length_x / 2.0, width_y / 2.0, height_z / 2.0)):
            bd.Box(length_x, width_y, height_z)
    return bp.part


def make_plate_with_hole(
    length_x: float = 100.0,
    width_y: float = 40.0,
    thickness_z: float = 4.0,
    hole_diameter: float = 10.0,
) -> Any:
    """Create a 100x40x4 mm plate with a centered 10 mm through-hole."""
    import build123d as bd

    with bd.BuildPart() as bp:
        with bd.Locations((length_x / 2.0, width_y / 2.0, thickness_z / 2.0)):
            bd.Box(length_x, width_y, thickness_z)
            bd.Cylinder(
                radius=hole_diameter / 2.0,
                height=thickness_z + 2.0,
                mode=bd.Mode.SUBTRACT,
            )
    return bp.part


def make_manifold_block_code(
    length: float = 60.0,
    width: float = 40.0,
    height: float = 30.0,
    bore_d: float = 12.0,
    cross_bore_d: float = 8.0,
    mount_hole_d: float = 5.0,
) -> tuple[str, float]:
    """Return parametric build123d code for a manifold block and its exact analytical volume."""
    r_main = bore_d / 2.0
    r_cross = cross_bore_d / 2.0
    r_mount = mount_hole_d / 2.0
    # Cross bore meets main bore cleanly? Keep bores offset so analytical subtraction is exact!
    # Main bore along X at (y=20, z=20). Cross bore along Y at (x=30, z=8) -> clear separation!
    # Four corner mounting holes along Z at x in {8, 52}, y in {7, 33} -> check clearance:
    # Distance from (x=8, y=7) to y=20 is 13 mm > r_main(6)+r_mount(2.5)=8.5 mm.
    # Distance from (x=8, y=7) to x=30 is 22 mm > r_cross(4)+r_mount(2.5)=6.5 mm.
    # So ZERO bore intersections -> exact analytical volume!
    vol = (
        length * width * height
        - math.pi * (r_main**2) * length
        - math.pi * (r_cross**2) * width
        - 4.0 * math.pi * (r_mount**2) * height
    )

    code = f"""
import build123d as bd

L = float(PARAMS.get("length", {length}))
W = float(PARAMS.get("width", {width}))
H = float(PARAMS.get("height", {height}))
bore_d = float(PARAMS.get("bore_d", {bore_d}))
cross_bore_d = float(PARAMS.get("cross_bore_d", {cross_bore_d}))
mount_hole_d = float(PARAMS.get("mount_hole_d", {mount_hole_d}))

with bd.BuildPart() as bp:
    with bd.Locations((L / 2.0, W / 2.0, H / 2.0)):
        bd.Box(L, W, H)
    # Main bore along X at y=W/2, z=20 (or 0.67*H)
    with bd.Locations((L / 2.0, W / 2.0, 20.0)):
        bd.Cylinder(radius=bore_d / 2.0, height=L + 2.0, rotation=(0, 90, 0), mode=bd.Mode.SUBTRACT)
    # Cross bore along Y at x=L/2, z=8 (disjoint from main bore)
    with bd.Locations((L / 2.0, W / 2.0, 8.0)):
        bd.Cylinder(radius=cross_bore_d / 2.0, height=W + 2.0, rotation=(90, 0, 0), mode=bd.Mode.SUBTRACT)
    # 4 vertical mounting holes
    for mx in (8.0, L - 8.0):
        for my in (7.0, W - 7.0):
            with bd.Locations((mx, my, H / 2.0)):
                bd.Cylinder(radius=mount_hole_d / 2.0, height=H + 2.0, mode=bd.Mode.SUBTRACT)

result = BuildOutput(
    parts=[PartSpec(id="manifold_block", name="Manifold Block", shape=bp.part, color="#3b82f6", material="Aluminum-6061")]
)
"""
    return code, vol


def make_butt_hinge_parts() -> tuple[Any, Any, Any]:
    """Build a collision-free 3-body butt hinge (Leaf A, Leaf B, Pin) centered at (0, 0, z).

    At 0 deg (flat open), both leaf plates lie in y in [-3.5, -0.5] starting at |x| >= 6.0 mm.
    Knuckle outer radius is 5.5 mm, inner radius 2.8 mm, pin radius 2.5 mm.
    Rotating Leaf B CCW by +theta around the Z axis for theta in [0, 180] deg moves it cleanly
    through the -X/+Y half-plane to y in [0.5, 3.5] at 180 deg with >= 1.0 mm clearance.
    """
    import build123d as bd

    pin_r = 2.5
    knuckle_in_r = 2.8
    knuckle_out_r = 5.5
    height = 60.0
    plate_w = 22.0  # extends from |x|=6.0 to |x|=28.0
    plate_t = 3.0
    plate_y_min = -3.5
    plate_y_center = plate_y_min + plate_t / 2.0  # -2.0
    plate_x_start = 6.0

    # Pin
    with bd.BuildPart() as pin_bp:
        with bd.Locations((0.0, 0.0, height / 2.0)):
            bd.Cylinder(radius=pin_r, height=height)
    pin = pin_bp.part

    # Leaf A knuckles: 3 bands along Z with 0.8 mm axial gaps
    a_bands = [(0.0, 11.6), (24.4, 35.6), (48.4, 60.0)]
    with bd.BuildPart() as leaf_a_bp:
        # Plate at -X
        with bd.Locations((-(plate_x_start + plate_w / 2.0), plate_y_center, height / 2.0)):
            bd.Box(plate_w, plate_t, height)
        for z0, z1 in a_bands:
            bh = z1 - z0
            zc = (z0 + z1) / 2.0
            with bd.Locations((0.0, 0.0, zc)):
                bd.Cylinder(radius=knuckle_out_r, height=bh)
            # Bridge tab strictly within this knuckle's Z band
            with bd.Locations((-(plate_x_start / 2.0 + 1.5), plate_y_center, zc)):
                bd.Box(plate_x_start + 3.0, plate_t, bh)
            with bd.Locations((0.0, 0.0, zc)):
                bd.Cylinder(radius=knuckle_in_r, height=bh + 0.4, mode=bd.Mode.SUBTRACT)
    leaf_a = leaf_a_bp.part

    # Leaf B knuckles: 2 bands along Z in between Leaf A's knuckles
    b_bands = [(12.4, 23.6), (36.4, 47.6)]
    with bd.BuildPart() as leaf_b_bp:
        # Plate at +X
        with bd.Locations((plate_x_start + plate_w / 2.0, plate_y_center, height / 2.0)):
            bd.Box(plate_w, plate_t, height)
        for z0, z1 in b_bands:
            bh = z1 - z0
            zc = (z0 + z1) / 2.0
            with bd.Locations((0.0, 0.0, zc)):
                bd.Cylinder(radius=knuckle_out_r, height=bh)
            with bd.Locations(((plate_x_start / 2.0 + 1.5), plate_y_center, zc)):
                bd.Box(plate_x_start + 3.0, plate_t, bh)
            with bd.Locations((0.0, 0.0, zc)):
                bd.Cylinder(radius=knuckle_in_r, height=bh + 0.4, mode=bd.Mode.SUBTRACT)
    leaf_b = leaf_b_bp.part

    return leaf_a, leaf_b, pin
