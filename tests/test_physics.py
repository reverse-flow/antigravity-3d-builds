"""Physics scene generation and MuJoCo simulation verification tests."""

from __future__ import annotations

import math
from pathlib import Path

import trimesh


def _make_sample_parts(tmp_path: Path) -> tuple[list[dict], list[dict], dict[str, Path]]:
    base_mesh = trimesh.creation.box(extents=[40.0, 20.0, 10.0])
    base_mesh.apply_translation([0.0, 0.0, 5.0])
    arm_mesh = trimesh.creation.box(extents=[50.0, 10.0, 6.0])
    arm_mesh.apply_translation([25.0, 0.0, 15.0])

    base_stl = tmp_path / "base.stl"
    arm_stl = tmp_path / "arm.stl"
    base_mesh.export(str(base_stl))
    arm_mesh.export(str(arm_stl))

    parts_data = [
        {
            "id": "base",
            "name": "Base",
            "color": "#64748b",
            "material": "PLA",
            "bbox": {"min": [-20.0, -10.0, 0.0], "max": [20.0, 10.0, 10.0], "size": [40.0, 20.0, 10.0]},
            "volumeMm3": float(base_mesh.volume),
            "massG": float(base_mesh.volume * 0.00124),
            "com": [0.0, 0.0, 5.0],
            "mesh": {
                "positions": base_mesh.vertices.flatten().tolist(),
                "normals": base_mesh.vertex_normals.flatten().tolist(),
                "indices": base_mesh.faces.flatten().tolist(),
            },
        },
        {
            "id": "arm",
            "name": "Swing Arm",
            "color": "#f97316",
            "material": "PLA",
            "bbox": {"min": [0.0, -5.0, 12.0], "max": [50.0, 5.0, 18.0], "size": [50.0, 10.0, 6.0]},
            "volumeMm3": float(arm_mesh.volume),
            "massG": float(arm_mesh.volume * 0.00124),
            "com": [25.0, 0.0, 15.0],
            "mesh": {
                "positions": arm_mesh.vertices.flatten().tolist(),
                "normals": arm_mesh.vertex_normals.flatten().tolist(),
                "indices": arm_mesh.faces.flatten().tolist(),
            },
        },
    ]

    joints = [
        {"type": "fixed", "parent": "world", "child": "base", "anchor": [0.0, 0.0, 5.0], "axis": [0.0, 0.0, 1.0]},
        {"type": "hinge", "parent": "base", "child": "arm", "anchor": [0.0, 0.0, 15.0], "axis": [0.0, 1.0, 0.0]},
    ]
    return parts_data, joints, {"base": base_stl, "arm": arm_stl}


def test_build_physics_scene(tmp_path: Path) -> None:
    """build_physics_scene outputs valid convex hulls, positive masses, CoMs, and joints."""
    from agy_3d_builds.physics_engine import build_physics_scene

    parts_data, joints, _ = _make_sample_parts(tmp_path)
    scene = build_physics_scene(parts_data, joints)

    assert "bodies" in scene and "joints" in scene
    assert len(scene["bodies"]) == 2
    assert len(scene["joints"]) == 2

    for body in scene["bodies"]:
        assert body["partId"] in ("base", "arm")
        assert body["massKg"] > 0.0 if "massKg" in body else body.get("mass", 0.0) > 0.0
        com = body["com"]
        assert len(com) == 3 and all(math.isfinite(float(v)) for v in com)
        # Convex hull vertices present
        hull = body.get("hull") or body.get("hullVertices") or body.get("vertices")
        if isinstance(hull, dict):
            verts = hull.get("vertices") or hull.get("positions")
            assert verts and len(verts) >= 4
        elif hull is not None:
            assert len(hull) >= 4


def test_run_mujoco_hinged_simulation(tmp_path: Path) -> None:
    """MuJoCo simulation of hinged arm produces motion, unit [x,y,z,w] quaternions, and bounded values."""
    from agy_3d_builds.physics_engine import run_mujoco_simulation

    parts_data, joints, stl_paths = _make_sample_parts(tmp_path)
    sim = run_mujoco_simulation(
        parts_data=parts_data,
        joints=joints,
        stl_paths=stl_paths,
        duration_s=1.0,
        gravity=[0.0, 0.0, -9.81],
    )

    frames = sim["mujocoFrames"]
    assert sim["fps"] >= 15
    assert len(frames) >= 10

    arm_positions = []
    arm_quats = []
    for frame in frames:
        assert math.isfinite(float(frame["t"]))
        poses = frame["poses"]
        assert "arm" in poses
        for pid, pose in poses.items():
            pos = pose["pos"]
            quat = pose["quat"]
            assert len(pos) == 3 and all(math.isfinite(float(c)) for c in pos)
            assert len(quat) == 4 and all(math.isfinite(float(c)) for c in quat)
            qnorm = math.sqrt(sum(float(c) ** 2 for c in quat))
            assert abs(qnorm - 1.0) < 1e-3, f"Non-unit quaternion for {pid}: {quat} (norm={qnorm})"
            # Sanity bound: no runaway explosion (10 meters max for a 50 mm arm)
            assert all(abs(float(c)) < 10_000.0 for c in pos), f"Runaway position for {pid}: {pos}"
        arm_positions.append(poses["arm"]["pos"])
        arm_quats.append(poses["arm"]["quat"])

    # Confirm non-zero motion under gravity for the hinged arm
    p0 = arm_positions[0]
    max_disp = max(
        math.sqrt(sum((a - b) ** 2 for a, b in zip(p, p0))) for p in arm_positions
    )
    q0 = arm_quats[0]
    max_dq = max(
        math.sqrt(sum((a - b) ** 2 for a, b in zip(q, q0))) for q in arm_quats
    )
    assert max_disp > 1e-4 or max_dq > 1e-3, f"Expected non-zero motion, got disp={max_disp}, dq={max_dq}"
