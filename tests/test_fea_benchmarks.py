"""Analytical FEA benchmark and FDM knockdown verification tests."""

from __future__ import annotations

from pathlib import Path

import build123d as bd
import pytest

from conftest import make_cantilever_box, make_plate_with_hole


def _assert_mesh_aligned(result: dict) -> None:
    mesh = result["mesh"]
    positions = mesh["positions"]
    normals = mesh["normals"]
    indices = mesh["indices"]
    vm = mesh["vonMisesMPa"]
    disp = mesh["displacements"]

    assert len(positions) > 0 and len(positions) % 3 == 0
    n_verts = len(positions) // 3
    assert len(normals) == len(positions)
    assert len(indices) > 0 and len(indices) % 3 == 0
    assert len(vm) == n_verts
    assert len(disp) == len(positions)
    assert max(indices) < n_verts
    assert min(indices) >= 0


def test_fea_cantilever_bar_benchmark(tmp_path: Path) -> None:
    """6 x 20 x 100 mm Aluminum 6061 cantilever bar, 100 N vertical tip load along 6 mm axis.

    Analytical Euler-Bernoulli:
      I = b * h^3 / 12 = 20 * 6^3 / 12 = 360 mm^4
      sigma_max = M * c / I = (100 * 100) * 3 / 360 = 83.333 MPa
      delta_max = F * L^3 / (3 * E * I) = 100 * 100^3 / (3 * 68900 * 360) = 1.3440 mm
    """
    from agy_3d_builds.fea_solver import run_stress_test

    bar = make_cantilever_box(length_x=100.0, width_y=20.0, height_z=6.0)
    step_path = tmp_path / "cantilever.step"
    bd.export_step(bar, str(step_path))

    res = run_stress_test(
        step_path=step_path,
        part_id="cantilever",
        material="Aluminum-6061",
        infill_percent=100.0,
        layer_direction="xy",
        fixed_faces=[{"selector": "min_x"}],
        loads=[{"type": "force", "selector": "max_x", "vector_N": [0.0, 0.0, -100.0]}],
        backend="auto",
    )

    sigma_expected = 83.3333
    delta_expected = 1.3440

    peak_vm = float(res["peakVonMisesMPa"])
    max_disp = float(res["maxDeflectionMm"])

    vm_err = abs(peak_vm - sigma_expected) / sigma_expected
    disp_err = abs(max_disp - delta_expected) / delta_expected

    assert vm_err <= 0.05, f"peakVonMisesMPa={peak_vm:.3f} vs {sigma_expected:.3f} ({vm_err*100:.2f}% error)"
    assert disp_err <= 0.05, f"maxDeflectionMm={max_disp:.4f} vs {delta_expected:.4f} ({disp_err*100:.2f}% error)"
    assert res["yieldMPa"] == pytest.approx(276.0, rel=0.02)
    assert res["safetyFactor"] > 2.5
    assert "handCalc" in res and res["handCalc"]["formula"]
    assert "disclaimer" in res and len(res["disclaimer"]) > 20
    _assert_mesh_aligned(res)


def test_fea_plate_with_central_hole_benchmark(tmp_path: Path) -> None:
    """100 x 40 x 4 mm Mild Steel plate with 10 mm central hole under 5000 N axial tension.

    Target: peakVonMisesMPa within 10% of 101 MPa (K_t ~= 2.42, net stress 41.67 MPa).
    """
    from agy_3d_builds.fea_solver import run_stress_test

    plate = make_plate_with_hole(length_x=100.0, width_y=40.0, thickness_z=4.0, hole_diameter=10.0)
    step_path = tmp_path / "plate_hole.step"
    bd.export_step(plate, str(step_path))

    res = run_stress_test(
        step_path=step_path,
        part_id="plate_hole",
        material="Mild-Steel",
        infill_percent=100.0,
        layer_direction="xy",
        fixed_faces=[{"selector": "min_x"}],
        loads=[{"type": "force", "selector": "max_x", "vector_N": [5000.0, 0.0, 0.0]}],
        backend="auto",
    )

    peak_vm = float(res["peakVonMisesMPa"])
    target = 101.0
    rel_err = abs(peak_vm - target) / target
    assert rel_err <= 0.10, f"peakVonMisesMPa={peak_vm:.2f} vs {target:.2f} ({rel_err*100:.2f}% error)"
    assert res["yieldMPa"] == pytest.approx(250.0, rel=0.02)
    _assert_mesh_aligned(res)


def test_fea_fdm_infill_and_layer_knockdown(tmp_path: Path) -> None:
    """PLA 20% infill reduces effectiveYieldMPa & safetyFactor and increases deflection; Z layer < XY."""
    from agy_3d_builds.fea_solver import run_stress_test

    bar = make_cantilever_box(length_x=80.0, width_y=20.0, height_z=8.0)
    step_path = tmp_path / "pla_bar.step"
    bd.export_step(bar, str(step_path))

    common = dict(
        step_path=step_path,
        part_id="pla_bar",
        material="PLA",
        fixed_faces=[{"selector": "min_x"}],
        loads=[{"type": "force", "selector": "max_x", "vector_N": [0.0, 0.0, -20.0]}],
        backend="auto",
    )

    res_100_xy = run_stress_test(infill_percent=100.0, layer_direction="xy", **common)
    res_20_xy = run_stress_test(infill_percent=20.0, layer_direction="xy", **common)
    res_100_z = run_stress_test(infill_percent=100.0, layer_direction="z", **common)

    assert res_20_xy["effectiveYieldMPa"] < res_100_xy["effectiveYieldMPa"]
    assert res_20_xy["safetyFactor"] < res_100_xy["safetyFactor"]
    assert res_20_xy["maxDeflectionMm"] > res_100_xy["maxDeflectionMm"]
    assert res_100_z["effectiveYieldMPa"] < res_100_xy["effectiveYieldMPa"]

    for r in (res_100_xy, res_20_xy, res_100_z):
        assert "handCalc" in r and isinstance(r["handCalc"], dict)
        assert "formula" in r["handCalc"] and r["handCalc"]["formula"]
        assert "disclaimer" in r and "unverified" in r["disclaimer"].lower()
